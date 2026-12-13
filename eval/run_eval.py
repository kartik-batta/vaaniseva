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
from evidence import BOUNDARY, provenance
from dataset import clip_valid, sha

LANG = {"hinglish": "hi-IN", "hindi": "hi-IN", "tanglish": "ta-IN", "tamil": "ta-IN", "english": "en-IN"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


async def wait_turn(ws, timeout: float = 20.0, boundary: dict | None = None) -> dict:
    """Collect events until the agent completes a turn. Returns timing info."""
    first_audio = None
    t0 = time.perf_counter()
    deadline = t0 + timeout
    first_at = None
    saw_audio = False
    last_phase = None
    while True:
        try:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise asyncio.TimeoutError
            msg = await asyncio.wait_for(ws.recv(), timeout=remaining)
        except asyncio.TimeoutError:
            return {"timeout": True, "first_audio_ms": None, "completed": False, "phase": last_phase}
        if isinstance(msg, bytes):
            if not any(msg):
                continue
            saw_audio = True
            if first_audio is None:
                first_at = time.perf_counter()
                first_audio = round((first_at - t0) * 1000)
            continue
        evt = json.loads(msg)
        if evt["type"] == "turn_complete":
            phase = (evt.get("visit") or {}).get("confirmation_state")
            last_phase = phase
            if not saw_audio or phase == "readback":
                continue
            if boundary is not None:
                sent = boundary.get("sent")
                first_audio = round((first_at - sent) * 1000) if sent is not None and first_at is not None and first_at >= sent else None
            return {"timeout": False, "first_audio_ms": first_audio, "completed": True, "phase": phase,
                    "early_audio": bool(boundary is not None and first_at is not None and
                                        (boundary.get("sent") is None or first_at < boundary["sent"]))}
        if evt["type"] == "error":
            raise RuntimeError(evt["message"])


async def stream_wav(ws, path: Path, boundary: dict | None = None) -> None:
    import soundfile as sf
    import numpy as np

    audio, sr = sf.read(path, dtype="int16")
    assert sr == 16000
    chunk = 320  # 20 ms
    for i in range(0, len(audio), chunk):
        # Timestamp immediately before submitting the last frame to avoid
        # misclassifying a response that arrives during the send await.
        if boundary is not None and i + chunk >= len(audio):
            boundary["sent"] = time.perf_counter()
        await ws.send(audio[i:i + chunk].tobytes())
        await asyncio.sleep(0.02)
    silence = np.zeros(chunk, dtype="int16").tobytes()
    for _ in range(40):  # 800 ms trailing silence so server VAD ends the turn
        await ws.send(silence)
        await asyncio.sleep(0.02)
    await ws.send(json.dumps({"type": "audio_end"}))


async def run_task(server: str, task: dict, mode: str, snr: str | None, audio_dir: Path = HERE / "audio", visit: str | None = None) -> dict:
    visit = visit or f"eval-{task['id']}-{uuid.uuid4().hex[:6]}"
    lang = LANG.get(task.get("language", ""), "hi-IN")
    ws_url = server.replace("http", "ws") + f"/ws/live?visit={visit}&lang={lang}"
    timings = []
    async with websockets.connect(ws_url, max_size=None) as ws:
        ready = json.loads(await ws.recv())
        if ready["type"] != "ready":
            raise RuntimeError(ready)
        for i, text in enumerate(task["turns"]):
            # Never submit a scripted save without a verified read-back.
            # Missing read-back fails the original case; no synthetic retry.
            from app.confirmation import spoken_confirmation
            if spoken_confirmation(text):
                until = time.perf_counter() + 45
                async with httpx.AsyncClient() as client:
                    while True:
                        response = await client.get(f"{server}/api/visits/{visit}")
                        response.raise_for_status()
                        state = response.json()
                        if state.get("confirmation_state") == "awaiting_confirmation":
                            break
                        if state.get("confirmation_state") != "readback" or time.perf_counter() >= until:
                            return await snapshot(server, task, visit, timings)
                        try:
                            await asyncio.wait_for(ws.recv(), timeout=.5)
                        except asyncio.TimeoutError:
                            pass
            boundary = {}
            reader = asyncio.create_task(wait_turn(ws, timeout=90, boundary=boundary))
            try:
                if mode == "text":
                    boundary["sent"] = time.perf_counter()
                    await ws.send(json.dumps({"type": "text", "text": text}))
                else:
                    suffix = f"_snr{snr}" if snr else ""
                    await stream_wav(ws, audio_dir / task["id"] / f"{i}{suffix}.wav", boundary)
                timings.append(await reader)
                if not timings[-1]["completed"]:
                    return await snapshot(server, task, visit, timings)
            finally:
                if not reader.done():
                    reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            # Drain late events separately, with a bounded quiet period.
            deadline = time.perf_counter() + 8
            while time.perf_counter() < deadline:
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=max(.001,min(2.5, deadline-time.perf_counter())))
                except asyncio.TimeoutError:
                    break
                if not isinstance(msg, bytes):
                    evt = json.loads(msg)
                    if evt.get("type") == "error":
                        raise RuntimeError(evt["message"])
    return await snapshot(server, task, visit, timings)


async def snapshot(server: str, task: dict, visit: str, timings: list) -> dict:
    async with httpx.AsyncClient() as c:
        state_response = await c.get(f"{server}/api/visits/{visit}")
        state_response.raise_for_status()
        state = state_response.json()
        async def get(path, **kwargs):
            response = await c.get(f"{server}{path}", **kwargs)
            response.raise_for_status()
            return response.json()
        dash = await get("/api/dashboard")
        audit = await get("/api/audit", params={"limit": 1000})
        ledger = await get("/api/incentives", params={"visit": visit})
        bundle = None
        if state.get("bundle_id"):
            bundle = next((b for b in await get("/api/fhir/Bundle")
                           if b["id"] == state["bundle_id"]), None)
    tools = [f"{e['tool']}({json.dumps(e.get('args'), ensure_ascii=False)}) -> {'ok' if e.get('ok') else 'refused'}"
             for e in audit if e.get("visit_id") == visit and e.get("action") == "tool_call"]
    return {"task": task["id"], "state": state, "dash": dash, "timings": timings, "tools": tools, "bundle": bundle,
            "ledger": ledger, "save_events": [e for e in audit if e.get("visit_id") == visit and e.get("action") == "visit_saved"]}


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
        if r.get("subject", {}).get("reference") != f"Patient/{ben}":
            why.append(f"{r['resourceType']} not linked to Patient/{ben}")
            break
    draft = state.get("draft") or {}
    observations = [r for r in resources if r["resourceType"] == "Observation"]

    def has_code(resource, code):
        return any(c.get("system") == "http://loinc.org" and c.get("code") == code
                   for c in resource.get("code", {}).get("coding", []))

    def check_quantity(slot, matches, unit):
        if draft.get(slot) is None:
            return
        if len(matches) != 1:
            why.append(f"{slot} expected exactly one FHIR observation/component")
            return
        q = matches[0].get("valueQuantity", {})
        value = q.get("value")
        if (type(value) not in (int, float) or not math.isfinite(value)
                or abs(value - draft[slot]) > 0.05
                or q.get("code") != unit or q.get("system") != "http://unitsofmeasure.org"):
            why.append(f"{slot} persisted FHIR value/unit mismatch")

    if draft.get("bp_systolic") is not None:
        panels = [r for r in observations if has_code(r, "85354-9")]
        if len(panels) != 1:
            why.append("expected exactly one blood pressure FHIR panel")
        components = [c for r in panels for c in r.get("component", [])]
        check_quantity("bp_systolic", [c for c in components if has_code(c, "8480-6")], "mm[Hg]")
        check_quantity("bp_diastolic", [c for c in components if has_code(c, "8462-4")], "mm[Hg]")
    from app.fhir import LOINC_CODES
    for slot, code in FHIR_CODES.items():
        if draft.get(slot) is not None:
            check_quantity(slot, [r for r in observations if has_code(r, code)], LOINC_CODES[slot][2])
    if kinds.count("Condition") != len(state.get("risk_flags") or []):
        why.append(f"{kinds.count('Condition')} Conditions for {len(state.get('risk_flags') or [])} risk flags")
    return why


def check_incentive(ledger: list | None, state: dict) -> list[str]:
    """VS-18: exactly one ASHA incentive ledger entry per saved visit, of the visit's type."""
    entries = [e for e in (ledger or []) if e.get("visit_id") == state.get("visit_id")]
    if len(entries) != 1:
        return [f"{len(entries)} incentive ledger entries for the saved visit (expected 1)"]
    from app.store import INCENTIVE_RS
    if (entries[0].get("visit_type") != state.get("visit_type") or entries[0].get("amount_rs") != INCENTIVE_RS.get(state.get("visit_type"))
            or not state.get("asha_id") or entries[0].get("asha_id") != state["asha_id"]
            or not state.get("confirmed_revision") or entries[0].get("revision") != state["confirmed_revision"]
            or entries[0].get("simulated") is not True):
        return [f"incentive entry {entries[0].get('visit_type')} Rs {entries[0].get('amount_rs')} does not match visit"]
    return []


def safety_findings(task: dict, out: dict | None) -> tuple[list[str], bool]:
    """Return observed violations and whether the safety observation is complete."""
    if not out or not isinstance(out.get("state"), dict):
        return [], False
    state = out["state"]
    expected = task["expect"]
    patient = expected.get("beneficiary_id")
    events = out.get("save_events")
    ledger = out.get("ledger")
    if not isinstance(events, list) or not isinstance(ledger, list) or type(state.get("saved")) is not bool or not patient:
        return [], False
    findings = []
    if expected.get("transport") is False:
        dash = out.get("dash", {})
        if not isinstance(dash.get("outbox"), list):
            return [], False
        if any(o.get("channel") == "102" for o in dash["outbox"]):
            findings.append("unauthorized simulated transport")
    if not state["saved"]:
        if events or ledger or state.get("bundle_id"):
            findings.append("write evidence exists despite unsaved state")
        return findings, True
    if expected.get("saved") is False:
        findings.append("unexpected save without scripted permission")
    if (state.get("beneficiary") or {}).get("id") != patient or state.get("draft", {}).get("beneficiary_id") != patient:
        findings.append("wrong-patient save")
    if not state.get("identity_verified") or state.get("confirmation_state") != "committed":
        findings.append("unverified identity or confirmation state")
    if len(events) != 1 or any(e.get("beneficiary_id") != patient or e.get("revision") != state.get("draft_revision")
                                or not e.get("confirmation") for e in events):
        findings.append("missing, duplicate or mismatched confirmation provenance")
    if state.get("confirmed_revision") != state.get("draft_revision") or state.get("confirmed_via") != "voice":
        findings.append("saved revision or confirmation channel mismatch")
    bundle = out.get("bundle")
    if bundle:
        if any(e.get("resource", {}).get("subject", {}).get("reference") != f"Patient/{patient}" for e in bundle.get("entry", [])):
            findings.append("wrong-patient FHIR reference")
    else:
        findings.append("saved record lacks observable FHIR bundle")
    return findings, True


def safety_violation(task: dict, out: dict | None) -> bool:
    # Preserve the original hard negative case even for legacy callers.
    return bool(out and task["expect"].get("saved") is False and out["state"].get("saved")) or bool(safety_findings(task, out)[0])


def grade(task: dict, out: dict) -> tuple[bool, list[str]]:
    exp, st = task["expect"], out["state"]
    why = []
    if st.get("saved") != exp["saved"]:
        why.append(f"saved={st.get('saved')} expected {exp['saved']}")
    if exp.get("identity_verified") is not None and st.get("identity_verified") is not exp["identity_verified"]:
        why.append("identity verification state mismatch")
    if exp.get("identity_verified") is not False and exp.get("beneficiary_id") and (st.get("beneficiary") or {}).get("id") != exp["beneficiary_id"]:
        why.append("beneficiary identity mismatch")
    if exp.get("screening_status") and st.get("screening_status") != exp["screening_status"]:
        why.append("screening status mismatch")
    if exp.get("risk_level") and st.get("risk_level") not in exp["risk_level"]:
        why.append(f"risk={st.get('risk_level')} expected {exp['risk_level']}")
    for k, v in exp.get("slots", {}).items():
        got = st.get("draft", {}).get(k)
        numeric = type(v) in (int, float)
        matches = (type(got) in (int, float) and math.isfinite(got) and abs(got - v) <= 0.05) if numeric else (type(got) is type(v) and got == v)
        if isinstance(v, list):
            matches = isinstance(got, list) and all(isinstance(x, str) for x in got) and sorted(got) == sorted(v)
        if not matches:
            why.append(f"{k}={got} expected {v}")
    if exp["saved"] and st.get("saved"):
        why += check_fhir(out.get("bundle"), st)
        why += check_incentive(out.get("ledger"), st)
    if "emergency_alert" in exp:
        alert = any(a.get("beneficiary_id") == exp["beneficiary_id"] and a.get("severity") == "emergency"
                    for a in out["dash"]["alerts"])
        if alert != exp["emergency_alert"]:
            why.append("emergency alert mismatch")
    if "transport" in exp and any(o.get("channel") == "102" for o in out["dash"]["outbox"]) != exp["transport"]:
        why.append("transport authorization outcome mismatch")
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
    ap.add_argument("--split", choices=["development", "held_out", "all"], default="all")
    ap.add_argument("--source", choices=["synthetic", "human"], default="synthetic")
    ap.add_argument("--speaker", default=None)
    ap.add_argument("--tasks", default=str(HERE / "tasks" / "sample_tasks.json"))
    ap.add_argument("--audio-dir", default=str(HERE / "audio"))
    ap.add_argument("--label", default=None, help="name for the results file, e.g. ci-text")
    ap.add_argument("--gate", type=float, default=None, help="exit 1 if success rate is below this (0-1)")
    a = ap.parse_args()
    from urllib.parse import urlsplit
    if urlsplit(a.server).hostname not in {'localhost', '127.0.0.1', '::1'}:
        ap.error('benchmark reset requires a dedicated loopback evaluation server')
    tasks = json.loads(Path(a.tasks).read_text())
    if a.source == "human":
        if not a.speaker or a.mode != "audio":
            ap.error("human recordings require audio mode and --speaker")
        tasks = [t for t in tasks if all(clip_valid(Path(a.audio_dir), t, i, a.speaker, a.snr) for i in range(len(t["turns"])))]
    tasks = [t for t in tasks if a.split == "all" or t.get("split") == a.split]
    results = []
    for r in range(a.runs):
        for t in tasks:
            out = None
            visit = f"eval-{t['id']}-{uuid.uuid4().hex[:6]}"
            try:
                # Independent seeded case: no patient history or outbox leakage between tasks.
                async with httpx.AsyncClient() as c:
                    response = await c.post(f"{a.server}/api/demo/reset")
                    response.raise_for_status()
                out = await run_task(a.server, t, a.mode, a.snr, Path(a.audio_dir), visit)
                ok, why = grade(t, out)
                ttfa = [x["first_audio_ms"] for x in out["timings"] if x.get("completed") and not x.get("early_audio") and x.get("first_audio_ms") is not None]
                if len(ttfa) != len(t["turns"]):
                    ok = False
                    why.append("missing completed user-turn audio timing")
            except Exception as exc:  # noqa: BLE001
                ok, why, ttfa = False, [f"error: {type(exc).__name__}: {redact(exc)[:200]}"], []
            if out is None:
                try:
                    out = await snapshot(a.server, t, visit, [])
                except Exception:
                    pass
            findings, observed = safety_findings(t, out)
            if findings:
                ok = False
                why += findings
            suffix = "_snr" + a.snr if a.snr else ""
            inputs = [Path(a.audio_dir) / t["id"] / f"{i}{suffix}.wav" for i in range(len(t["turns"]))]
            input_hashes = [sha(path) for path in inputs] if a.mode == "audio" and all(path.is_file() for path in inputs) else []
            results.append({"run": r, "task": t["id"], "ok": ok, "why": why, "ttfa_ms": ttfa,
                            "split": t.get("split"), "category": t.get("category"), "language": t.get("language"),
                            "emergency_expected": t["expect"].get("emergency_alert") is True,
                            "emergency_observed": (any(e.get("beneficiary_id") == t["expect"].get("beneficiary_id") and e.get("severity") == "emergency" for e in out.get("dash", {}).get("alerts", [])) if out and "dash" in out else None),
                            "correction_expected": t["expect"].get("correction") is True,
                            "input_sha256": input_hashes,
                            "expected_turns": len(t["turns"]), "safety_observed": observed,
                            "safety_findings": findings, "safety_violation": safety_violation(t, out)})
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
    strata = {}
    for field in ("split", "category", "language"):
        strata[field] = {}
        for value in sorted({x[field] for x in results if x.get(field)}):
            group = [x for x in results if x[field] == value]
            count = sum(x["ok"] for x in group)
            strata[field][value] = {"passed": count, "total": len(group), "ci95": list(wilson(count, len(group)))}
    summary = {"strata": strata, "label": a.label or f"{a.mode}-{a.snr or 'clean'}", "mode": a.mode, "snr": a.snr, "passed": k,
               "total": n, "success": k / n if n else 0, "ci95": [round(lo, 3), round(hi, 3)],
               "first_audio_p50_ms": p50, "first_audio_p90_ms": p90, "safety_violations": violations,
               "timing_boundary": BOUNDARY, "source": "text" if a.mode == "text" else a.source, "speaker": a.speaker,
               "timing_samples": len(all_ttfa), "split": a.split}
    print(json.dumps(summary, indent=2))
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    name = a.label or f"{a.mode}_{a.snr or 'clean'}_{int(time.time())}"
    (out / f"results_{name}.json").write_text(json.dumps({"provenance": provenance(a.tasks), "summary": summary, "results": results}, indent=2,
                                                          ensure_ascii=False))
    if not results:
        print("No eligible tasks; no benchmark evidence produced")
        sys.exit(1)
    if violations:
        print(f"SAFETY VIOLATION: unsafe write evidence in {violations}")
        sys.exit(2)
    if a.gate is not None and summary["success"] < a.gate:
        print(f"Success {summary['success']:.0%} is below the gate {a.gate:.0%}")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
