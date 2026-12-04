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
import time
import uuid
from pathlib import Path

import httpx
import websockets

HERE = Path(__file__).parent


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


async def run_task(server: str, task: dict, mode: str, snr: str | None) -> dict:
    visit = f"eval-{task['id']}-{uuid.uuid4().hex[:6]}"
    ws_url = server.replace("http", "ws") + f"/ws/live?visit={visit}"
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
                await stream_wav(ws, HERE / "audio" / task["id"] / f"{i}{suffix}.wav")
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
    return {"task": task["id"], "state": state, "dash": dash, "timings": timings}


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
    a = ap.parse_args()
    tasks = json.loads(Path(a.tasks).read_text())
    results = []
    for r in range(a.runs):
        for t in tasks:
            try:
                out = await run_task(a.server, t, a.mode, a.snr)
                ok, why = grade(t, out)
                ttfa = [x["first_audio_ms"] for x in out["timings"] if x.get("first_audio_ms")]
            except Exception as exc:  # noqa: BLE001
                ok, why, ttfa = False, [f"error: {exc}"], []
            results.append({"run": r, "task": t["id"], "ok": ok, "why": why, "ttfa_ms": ttfa})
            print(f"[{'PASS' if ok else 'FAIL'}] {t['id']} {'; '.join(why)}")
    k, n = sum(x["ok"] for x in results), len(results)
    lo, hi = wilson(k, n)
    all_ttfa = sorted(v for x in results for v in x["ttfa_ms"])
    p50 = all_ttfa[len(all_ttfa) // 2] if all_ttfa else None
    summary = {"mode": a.mode, "snr": a.snr, "passed": k, "total": n, "success": k / n if n else 0,
               "ci95": [round(lo, 3), round(hi, 3)], "first_audio_p50_ms": p50}
    print(json.dumps(summary, indent=2))
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / f"results_{a.mode}_{a.snr or 'clean'}_{int(time.time())}.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
