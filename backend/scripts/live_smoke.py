"""Sprint 0 spike (VS-2): which Gemini Live model works with our key, how fast, and how it copes with noise.

  cd backend
  python scripts/live_smoke.py                                   # text turn on each candidate model
  python scripts/live_smoke.py --wav ../eval/audio/anc-priya-hrp/0.wav --noise street.wav --snr 10

For each model it reports: connect time, whether the full or the fallback ("safe")
config was accepted, first-audio latency after a text turn and after a spoken turn,
transcripts, tool calls, and whether a few seconds of noise alone made the model
"hear" speech (phantom turn). Results go to eval/results/smoke_<time>.json.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Awaitable, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from google.genai import types  # noqa: E402

from app.config import settings  # noqa: E402
from app.genai_client import live_models, make_client  # noqa: E402
from app.live_bridge import INPUT_MIME, build_config, default_connect  # noqa: E402
from app.security import redact  # noqa: E402
from app.store import Store  # noqa: E402
from app.tools import ToolRouter  # noqa: E402

# Preferred order when several are available; anything else the key lists for Live is tried after these.
PREFERRED = ["gemini-4-live", "gemini-3.8-live", "gemini-3.1-flash-live-preview",
             "gemini-live-2.5-flash-preview", "gemini-2.5-flash-native-audio-preview-12-2025"]
MAX_PROBES = 4


def order_models(available: list[str]) -> list[str]:
    rank = {m: i for i, m in enumerate(PREFERRED)}
    return sorted(dict.fromkeys(available), key=lambda m: (rank.get(m, len(PREFERRED)), "native-audio" not in m, m))
TEXT_TURN = "Priya Devi ka visit hai, MCP card 4471. Saatwa mahina, BP 140 by 90."
CHUNK = 320  # 20 ms at 16 kHz


def load_pcm16(path: str, noise: str | None = None, snr: float | None = None) -> bytes:
    import numpy as np
    import soundfile as sf

    audio, sr = sf.read(path, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != 16000:
        raise SystemExit(f"{path} is {sr} Hz; convert to 16 kHz mono first (e.g. ffmpeg -ar 16000 -ac 1)")
    if noise is not None and snr is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
        from mix_noise import mix  # noqa: PLC0415

        n, nsr = sf.read(noise, dtype="float32")
        if n.ndim > 1:
            n = n.mean(axis=1)
        if nsr != 16000:
            raise SystemExit(f"{noise} is {nsr} Hz; convert to 16 kHz mono first")
        audio = mix(audio, n, snr, np.random.default_rng(7))
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


async def stream_pcm(session: Any, pcm: bytes, trailing_silence_ms: int = 800) -> None:
    step = CHUNK * 2
    for i in range(0, len(pcm), step):
        await session.send_realtime_input(audio=types.Blob(data=pcm[i:i + step], mime_type=INPUT_MIME))
        await asyncio.sleep(0.02)
    silence = bytes(step)
    for _ in range(trailing_silence_ms // 20):
        await session.send_realtime_input(audio=types.Blob(data=silence, mime_type=INPUT_MIME))
        await asyncio.sleep(0.02)


async def run_turn(session: Any, router: ToolRouter, send: Callable[[], Awaitable[None]],
                   timeout: float = 25.0, max_model_turns: int = 3) -> dict[str, Any]:
    """Send one user turn, answer any tool calls, and collect what came back."""
    out: dict[str, Any] = {"first_audio_ms": None, "user_text": "", "agent_text": "", "tools": [],
                           "audio_bytes": 0, "timed_out": False}
    await send()
    t_end = time.perf_counter()

    async def collect() -> None:
        turns = 0
        while turns < max_model_turns:
            got_audio = awaiting_speech = False
            async for m in session.receive():
                sc = m.server_content
                if sc:
                    if sc.input_transcription and sc.input_transcription.text:
                        out["user_text"] += sc.input_transcription.text
                        router.on_user_text(sc.input_transcription.text)
                    if sc.output_transcription and sc.output_transcription.text:
                        out["agent_text"] += sc.output_transcription.text
                    if sc.model_turn and sc.model_turn.parts:
                        for p in sc.model_turn.parts:
                            if p.inline_data and p.inline_data.data:
                                got_audio = True
                                awaiting_speech = False
                                out["audio_bytes"] += len(p.inline_data.data)
                                if out["first_audio_ms"] is None:
                                    out["first_audio_ms"] = round((time.perf_counter() - t_end) * 1000)
                if m.tool_call and m.tool_call.function_calls:
                    awaiting_speech = True  # the model will speak about the tool results next
                    responses = []
                    for fc in m.tool_call.function_calls:
                        result = await router.call(fc.name, fc.args or {})
                        out["tools"].append({"name": fc.name, "args": fc.args, "ok": result.get("ok")})
                        responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result))
                    await session.send_tool_response(function_responses=responses)
            turns += 1
            # Stop once the model has spoken after the last tool result, so that speech
            # does not leak into the next measurement.
            if got_audio and not awaiting_speech:
                return

    try:
        await asyncio.wait_for(collect(), timeout=timeout)
    except asyncio.TimeoutError:
        out["timed_out"] = True
    return out


async def probe(model: str, pcm: bytes | None, noise_pcm: bytes | None) -> dict[str, Any]:
    s = replace(settings, model=model)
    result: dict[str, Any] = {"model": model, "connect_errors": []}
    connect = default_connect(s)
    session_cm = session = None
    for safe in (False, True):
        t0 = time.perf_counter()
        try:
            session_cm = connect(build_config(s, safe=safe))
            session = await asyncio.wait_for(session_cm.__aenter__(), timeout=20)
            result["connect_ms"] = round((time.perf_counter() - t0) * 1000)
            result["config"] = "safe" if safe else "full"
            break
        except Exception as exc:  # noqa: BLE001
            result["connect_errors"].append(f"{'safe' if safe else 'full'}: {redact(exc)[:300]}")
            session_cm = session = None
    if session is None:
        result["works"] = False
        return result

    router = ToolRouter(Store(Path(tempfile.mkdtemp())), visit_id=f"smoke-{model}")
    try:
        result["text_turn"] = await run_turn(session, router, lambda: session.send_realtime_input(text=TEXT_TURN))
        if pcm:
            result["audio_turn"] = await run_turn(session, router, lambda: stream_pcm(session, pcm))
        if noise_pcm:
            probe_out = await run_turn(session, router, lambda: stream_pcm(session, noise_pcm[:16000 * 2 * 4]),
                                       timeout=8, max_model_turns=1)
            probe_out["phantom_turn"] = bool(probe_out["user_text"].strip() or probe_out["audio_bytes"])
            result["noise_only"] = probe_out
        result["works"] = bool(result["text_turn"]["audio_bytes"])
    except Exception as exc:  # noqa: BLE001
        result["works"] = False
        result["error"] = redact(exc)[:300]
    finally:
        try:
            await session_cm.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass
    return result


def summarize(results: list[dict[str, Any]]) -> str:
    lines = [f"{'model':32} {'works':6} {'config':6} {'connect':>8} {'text TTFA':>10} {'audio TTFA':>11} {'phantom':>8}"]
    for r in results:
        t = r.get("text_turn", {}) or {}
        a = r.get("audio_turn", {}) or {}
        n = r.get("noise_only", {}) or {}
        lines.append(f"{r['model']:32} {str(r.get('works')):6} {r.get('config', '-'):6} "
                     f"{str(r.get('connect_ms', '-')):>8} {str(t.get('first_audio_ms', '-')):>10} "
                     f"{str(a.get('first_audio_ms', '-')):>11} {str(n.get('phantom_turn', '-')):>8}")
        for err in r.get("connect_errors", []):
            lines.append(f"    connect error ({err})")
        if t.get("tools"):
            lines.append(f"    tools after text turn: {[x['name'] for x in t['tools']]}")
        if a.get("user_text"):
            lines.append(f"    heard: {a['user_text'][:120]}")
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", help="models to probe (default: discovered from the key's model list)")
    ap.add_argument("--wav", help="16 kHz mono speech file for a spoken turn")
    ap.add_argument("--noise", help="16 kHz mono noise file (mixed into --wav and played alone)")
    ap.add_argument("--snr", type=float, default=10.0)
    a = ap.parse_args()
    if not (settings.api_key or settings.use_vertex):
        raise SystemExit("Set GEMINI_API_KEY in .env (or GOOGLE_GENAI_USE_VERTEXAI=true with ADC).")
    pcm = load_pcm16(a.wav, a.noise, a.snr if a.noise else None) if a.wav else None
    noise_pcm = load_pcm16(a.noise) if a.noise else None
    models = a.models
    if not models:
        try:
            found = live_models(make_client(settings.api_key, settings.use_vertex))
        except Exception as exc:  # noqa: BLE001
            print(f"model discovery failed: {redact(exc)[:200]}")
            found = []
        print(f"Live-capable models for this key: {', '.join(found) or 'none listed'}")
        models = order_models(found)[:MAX_PROBES] or PREFERRED[:MAX_PROBES]
    results = []
    for model in models:
        print(f"probing {model} ...", flush=True)
        results.append(await probe(model, pcm, noise_pcm))
    print()
    print(summarize(results))
    out_dir = Path(__file__).resolve().parents[2] / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"smoke_{int(time.time())}.json"
    path.write_text(json.dumps(results, indent=2, default=str, ensure_ascii=False))
    print(f"\nfull results: {path}")
    working = [r["model"] for r in results if r.get("works")]
    if working:
        print(f"Set GEMINI_LIVE_MODEL={working[0]} in .env (fastest-first order: {', '.join(working)})")


if __name__ == "__main__":
    asyncio.run(main())
