"""Synthesise CI test audio for every task turn (functional testing only, NOT the benchmark).

  python eval/synth_audio.py --out eval/audio_tts            # Gemini TTS if the key has a TTS model, else espeak-ng

Writes <out>/<task>/<turn>.wav (16 kHz mono) plus <turn>.json saying which engine made it, and
<out>/offline_note_<task>.wav (all turns of a task joined) for the offline voice-note scenario.
Same-family TTS inflates recognition scores, so these files are for checking that the system
works end to end in CI. Benchmark claims must use human recordings (Benchmark recorder tab).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app.security import redact  # noqa: E402

STYLE = {
    "hinglish": "Read this aloud as an Indian community health worker speaking quick, casual Hinglish:",
    "tanglish": "Read this aloud as a Tamil Nadu community health worker speaking casual Tanglish:",
    "english": "Read aloud as an Indian community health worker speaking English:",
}
ESPEAK_VOICE = {"hinglish": "hi", "tanglish": "ta", "english": "en-in"}


def resample(x: np.ndarray, sr: int, target: int = 16000) -> np.ndarray:
    if sr == target:
        return x.astype("float32")
    n = int(round(len(x) * target / sr))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype("float32")


def pick_tts_model(client) -> str | None:
    wanted = os.getenv("TTS_MODEL")
    if wanted:
        return wanted
    names = [m.name.split("/")[-1] for m in client.models.list() if "tts" in (m.name or "").lower()]
    names.sort(key=lambda n: (0 if "flash" in n else 1, n))
    return names[0] if names else None


def gemini_tts(client, model: str, text: str, language: str) -> np.ndarray:
    from google.genai import types

    resp = client.models.generate_content(
        model=model,
        contents=f"{STYLE.get(language, STYLE['hinglish'])} {text}",
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=os.getenv("TTS_VOICE", "Kore")))),
        ),
    )
    part = resp.candidates[0].content.parts[0].inline_data
    rate = int(re.search(r"rate=(\d+)", part.mime_type or "rate=24000").group(1))
    pcm = np.frombuffer(part.data, dtype="<i2").astype("float32") / 32768
    return resample(pcm, rate)


def gemini_tts_retry(client, model: str, text: str, language: str, budget: dict) -> np.ndarray:
    """Retry quota (429) and empty responses with backoff, within a shared wait budget (seconds)."""
    import time

    delay = 8.0
    for attempt in range(6):
        try:
            return gemini_tts(client, model, text, language)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            quota = "429" in msg or "RESOURCE_EXHAUSTED" in msg
            empty = "NoneType" in msg or "parts" in msg
            if (not quota and not empty) or attempt == 5:
                raise
            hint = re.search(r"retry\D{0,20}?(\d+(?:\.\d+)?)s", msg, re.IGNORECASE)
            wait = min(float(hint.group(1)) + 1 if hint else delay, 65.0)
            if budget["left"] < wait:
                raise
            budget["left"] -= wait
            print(f"    waiting {wait:.0f}s ({'quota' if quota else 'empty response'}), budget left {budget['left']:.0f}s")
            time.sleep(wait)
            delay = min(delay * 2, 60.0)
    raise RuntimeError("unreachable")


def espeak_tts(text: str, language: str) -> np.ndarray:
    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if not exe:
        raise RuntimeError("no TTS engine: install espeak-ng or give the key access to a Gemini TTS model")
    with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
        subprocess.run([exe, "-v", ESPEAK_VOICE.get(language, "hi"), "-s", "145", "-w", tmp.name, text], check=True)
        audio, sr = sf.read(tmp.name, dtype="float32")
    return resample(audio, sr)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "audio_tts"))
    ap.add_argument("--tasks", default=str(HERE / "tasks" / "sample_tasks.json"))
    ap.add_argument("--engine", choices=["auto", "gemini", "espeak"], default="auto")
    a = ap.parse_args()
    out = Path(a.out)
    tasks = json.loads(Path(a.tasks).read_text(encoding="utf-8"))

    client = model = None
    if a.engine in ("auto", "gemini") and (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        try:
            from app.genai_client import make_client

            client = make_client(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
            model = pick_tts_model(client)
        except Exception as exc:  # noqa: BLE001
            print(f"Gemini TTS unavailable: {redact(exc)[:200]}")
        if a.engine == "gemini" and not model:
            raise SystemExit("No Gemini TTS model available for this key")
    if a.engine == "auto" and client is not None and not model:
        print("No Gemini TTS model is available to this key; using espeak-ng")
    engine = f"gemini:{model}" if model else "espeak-ng"
    print(f"TTS engine: {engine}")

    silence = np.zeros(int(16000 * 0.6), dtype="float32")
    budget = {"left": float(os.getenv("TTS_MAX_WAIT", "480"))}
    fallbacks = 0
    for t in tasks:
        folder = out / t["id"]
        folder.mkdir(parents=True, exist_ok=True)
        clips = []
        for i, text in enumerate(t["turns"]):
            used = engine
            try:
                audio = gemini_tts_retry(client, model, text, t.get("language", "hinglish"), budget) if model \
                    else espeak_tts(text, t.get("language", "hinglish"))
            except Exception as exc:  # noqa: BLE001 - fall back per clip so one failure does not stop CI
                print(f"  {t['id']}/{i}: {engine} failed ({redact(exc)[:120]}), using espeak-ng")
                audio, used = espeak_tts(text, t.get("language", "hinglish")), "espeak-ng"
                fallbacks += 1
            audio = 0.9 * audio / max(1e-6, float(np.abs(audio).max()))
            sf.write(folder / f"{i}.wav", audio, 16000, subtype="PCM_16")
            (folder / f"{i}.json").write_text(json.dumps({"source": f"tts:{used}", "text": text}, ensure_ascii=False))
            clips.append(audio)
        note = np.concatenate([c for clip in clips for c in (clip, silence)])
        sf.write(out / f"offline_note_{t['id']}.wav", note, 16000, subtype="PCM_16")
        print(f"  {t['id']}: {len(clips)} turns")
    marker = out / ".complete"
    if model and fallbacks == 0:
        marker.write_text(engine)  # every clip came from the same Gemini TTS model: safe to cache
        print(f"All clips made with {engine}")
    else:
        marker.unlink(missing_ok=True)
        print(f"{fallbacks} clip(s) fell back to espeak-ng; audio will not be cached")


if __name__ == "__main__":
    main()
