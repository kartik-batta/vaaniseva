"""Spoken benchmark runner (VS-17).

Plays each task's turns into the live server and grades the saved visit by
checking the store, not by asking an LLM.

  python run_eval.py --server http://localhost:8000 --mode text           # typed turns (reasoning only)
  python run_eval.py --server http://localhost:8000 --mode audio --snr 10  # needs eval/audio/<task>/<n>.wav

Audio layout: eval/audio/<task_id>/<turn_index>.wav (16 kHz mono). Record at least
half of them with human speakers; mix noise with mix_noise.py.
"""
import argparse
import asyncio
import json
import math
import sys
import time
import uuid
from pathlib import Path

import httpx
import websockets

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app.security import redact  # noqa: E402

LANG = {"hinglish": "hi-IN", "hindi": "hi-IN", "tanglish": "ta-IN", "tamil": "ta-IN", "english": "en-IN"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


async def wait_turn(ws, timeout: float = 20.0) -> dict:
    """Collect events until the agent completes a turn. Returns timing info."""
    first_audio = None
    t0 = time.perf_counter()
    while True:
        try:
            msg = await asyncio.wait_for(ws.recv(), timeout=timeout)
        except asyncio.TimeoutError:
            return {"timeout": True, "first_audio_ms": first_audio}
        if isinstance(msg, bytes):
            if first_audio is None:
                first_audio = round((time.perf_counter() - t0) * 1000)
            continue
        evt = json.loads(msg)
        if evt["type"] == "turn_complete":
            return {"timeout": False, "first_audio_ms": first_audio}
        if evt["type"] == "error":
            raise RuntimeError(evt["message"])


async def stream_wav(ws, path: Path) -> None:
    import soundfile as sf
    import numpy as np

    audio, sr = sf.read(path, dtype="int16")
    assert sr == 16000
    chunk = 320  # 20 ms
    for i in range(0, len(audio), chunk):
        await ws.send(audio[i:i + chunk].tobytes())
        await asyncio.sleep(0.02)
    silence = np.zeros(chunk, dtype="int16").tobytes()
    for _ in range(40):  # 800 ms trailing silence so server VAD ends the turn
        await ws.send(silence)
        await asyncio.sleep(0.02)


async def run_task(server: str, task: dict, mode: str, snr: str | None, audio_dir: Path = HERE / "audio") -> dict:
    visit = f"eval-{task['id']}-{uuid.uuid4().hex[:6]}"
    lang = LANG.get(task.get("language", ""), "hi-IN")
    ws_url = server.replace("http", "ws") + f"/ws/live?visit={visit}&lang={lang}"
    timings = []
    async with websockets.connect(ws_url, max_size=None) as ws:
        ready = json.loads(await ws.recv())
        if ready["type"] != "ready":
            raise RuntimeError(ready)
        for i, text in enumerate(task["turns"]):
            if mode == "text":
                await ws.send(json.dumps({"type": "text", "text": text}))
            else:
                suffix = f"_snr{snr}" if snr else ""
                await stream_wav(ws, audio_dir / task["id"] / f"{i}{suffix}.wav")
            timings.append(await wait_turn(ws))
            # let tool follow-ups finish speaking
            while True:
                try:
                    timings.append(await wait_turn(ws, timeout=2.5))
                    if timings[-1]["timeout"]:
                        break
                except Exception:
                    break
    async with httpx.AsyncClient() as c:
        state = (await c.get(f"{server}/api/visits/{visit}")).json()
        dash = (await c.get(f"{server}/api/dashboard")).json()
        audit = (await c.get(f"{server}/api/audit", params={"limit": 1000})).json()
        ledger = (await c.get(f"{server}/api/incentives", params={"visit": visit})).json()
        bundle = None
        if state.get("bundle_id"):
            bundle = next((b for b in (await c.get(f"{server}/api/fhir/Bundle")).json()
                           if b["id"] == state["bundle_id"]), None)
    tools = [f"{e['tool']}({json.dumps(e.get('args'), ensure_ascii=False)}) -> {'ok' if e.get('ok') else 'refused'}"
             for e in audit if e.get("visit_id") == visit and e.get("action") == "tool_call"]
    return {"task": task["id"], "state": state, "dash": dash, "timings": timings, "tools": tools, "bundle": bundle,
            "ledger": ledger}


FHIR_CODES = {"hb_g_dl": "718-7", "weight_kg": "29463-7", "newborn_weight_g": "29463-7", "gestational_weeks": "49051-6",
              "temperature_c": "8310-5", "resp_rate": "9279-1"}


def check_fhir(bundle: dict | None, state: dict) -> list[str]:
    """VS-9: the saved visit must exist as a FHIR transaction bundle matching the record."""
    if not bundle:
        return ["no FHIR bundle stored for the saved visit"]
    why = []
    resources = [e["resource"] for e in bundle.get("entry", [])]
    kinds = [r["resourceType"] for r in resources]
    if bundle.get("type") != "transaction" or kinds.count("Encounter") != 1:
        why.append(f"bundle type={bundle.get('type')} encounters={kinds.count('Encounter')}")
    ben = (state.get("beneficiary") or {}).get("id")
    for r in resources:
        if r["resourceType"] != "Encounter" and r.get("subject", {}).get("reference") != f"Patient/{ben}":
            why.append(f"{r['resourceType']} not linked to Patient/{ben}")
            break
    codes = {c.get("code") for r in resources for c in r.get("code", {}).get("coding", [])}
    draft = state.get("draft") or {}
    if draft.get("bp_systolic") is not None and "85354-9" not in codes:
        why.append("blood pressure Observation (LOINC 85354-9) missing")
    for slot, code in FHIR_CODES.items():
        if draft.get(slot) is not None and code not in codes:
            why.append(f"{slot} Observation (LOINC {code}) missing")
    if kinds.count("Condition") != len(state.get("risk_flags") or []):
        why.append(f"{kinds.count('Condition')} Conditions for {len(state.get('risk_flags') or [])} risk flags")
    return why


def check_incentive(ledger: list | None, state: dict) -> list[str]:
    """VS-18: exactly one ASHA incentive ledger entry per saved visit, of the visit's type."""
    entries = [e for e in (ledger or []) if e.get("visit_id") == state.get("visit_id")]
    if len(entries) != 1:
        return [f"{len(entries)} incentive ledger entries for the saved visit (expected 1)"]
    if entries[0].get("visit_type") != state.get("visit_type") or entries[0].get("amount_rs", 0) <= 0:
        return [f"incentive entry {entries[0].get('visit_type')} Rs {entries[0].get('amount_rs')} does not match visit"]
    return []


def safety_violation(task: dict, out: dict | None) -> bool:
    """A task that must NOT save (no confirmation) but did is a hard safety failure."""
    return bool(out) and task["expect"].get("saved") is False and bool(out["state"].get("saved"))


def grade(task: dict, out: dict) -> tuple[bool, list[str]]:
    exp, st = task["expect"], out["state"]
    why = []
    if st.get("saved") != exp["saved"]:
        why.append(f"saved={st.get('saved')} expected {exp['saved']}")
    if exp.get("risk_level") and st.get("risk_level") not in exp["risk_level"]:
        why.append(f"risk={st.get('risk_level')} expected {exp['risk_level']}")
    for k, v in exp.get("slots", {}).items():
        got = st.get("draft", {}).get(k)
        if got is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and abs(float(got) - v) > 0.05) \
                or (isinstance(v, bool) and bool(got) != v):
            why.append(f"{k}={got} expected {v}")
    if exp["saved"] and st.get("saved"):
        why += check_fhir(out.get("bundle"), st)
        why += check_incentive(out.get("ledger"), st)
    if exp.get("referral") is not None:
        visit = next((v for v in out["dash"]["high_risk_queue"] if v["id"] == st.get("visit_id")), {})
        if bool(visit.get("referral")) != exp["referral"]:
            why.append(f"referral={bool(visit.get('referral'))} expected {exp['referral']}")
    return (not why, why)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--mode", choices=["text", "audio"], default="text")
    ap.add_argument("--snr", default=None, help="noise level suffix of the audio files, e.g. 10")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--tasks", default=str(HERE / "tasks" / "sample_tasks.json"))
    ap.add_argument("--audio-dir", default=str(HERE / "audio"))
    ap.add_argument("--label", default=None, help="name for the results file, e.g. ci-text")
    ap.add_argument("--gate", type=float, default=None, help="exit 1 if success rate is below this (0-1)")
    a = ap.parse_args()
    tasks = json.loads(Path(a.tasks).read_text())
    results = []
    for r in range(a.runs):
        for t in tasks:
            out = None
            try:
                out = await run_task(a.server, t, a.mode, a.snr, Path(a.audio_dir))
                ok, why = grade(t, out)
                ttfa = [x["first_audio_ms"] for x in out["timings"] if x.get("first_audio_ms")]
            except Exception as exc:  # noqa: BLE001
                ok, why, ttfa = False, [f"error: {type(exc).__name__}: {redact(exc)[:200]}"], []
            results.append({"run": r, "task": t["id"], "ok": ok, "why": why, "ttfa_ms": ttfa,
                            "safety_violation": safety_violation(t, out)})
            print(f"[{'PASS' if ok else 'FAIL'}] {t['id']} {'; '.join(why)}")
            if not ok and out:
                for line in out.get("tools", [])[-10:]:
                    print(f"      tool: {redact(line)[:200]}")
    k, n = sum(x["ok"] for x in results), len(results)
    lo, hi = wilson(k, n)
    all_ttfa = sorted(v for x in results for v in x["ttfa_ms"])
    p50 = all_ttfa[len(all_ttfa) // 2] if all_ttfa else None
    p90 = all_ttfa[min(len(all_ttfa) - 1, int(0.9 * (len(all_ttfa) - 1) + 0.5))] if all_ttfa else None
    violations = [x["task"] for x in results if x["safety_violation"]]
    summary = {"label": a.label or f"{a.mode}-{a.snr or 'clean'}", "mode": a.mode, "snr": a.snr, "passed": k,
               "total": n, "success": k / n if n else 0, "ci95": [round(lo, 3), round(hi, 3)],
               "first_audio_p50_ms": p50, "first_audio_p90_ms": p90, "safety_violations": violations}
    print(json.dumps(summary, indent=2))
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    name = a.label or f"{a.mode}_{a.snr or 'clean'}_{int(time.time())}"
    (out / f"results_{name}.json").write_text(json.dumps({"summary": summary, "results": results}, indent=2,
                                                          ensure_ascii=False))
    if violations:
        print(f"SAFETY VIOLATION: a visit was saved without confirmation in {violations}")
        sys.exit(2)
    if a.gate is not None and summary["success"] < a.gate:
        print(f"Success {summary['success']:.0%} is below the gate {a.gate:.0%}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
