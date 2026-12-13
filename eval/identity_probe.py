"""Bounded synthetic diagnostic: typed control + eSpeak + cached Gemini TTS.

Never a release gate. No new TTS API calls, clinical measurements, saves or
external actions. All three paths use the same scripted identity and fresh
Live sessions. Compare provider counts before and after explicit audio_end.
"""
import asyncio
import hashlib
import json
import tempfile
import time
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf

from scenarios import Conversation
from synth_audio import espeak_tts
from evidence import provenance
from app.security import redact

HERE = Path(__file__).resolve().parent
SERVER = "http://localhost:8000"
TASK = "anc-priya-hrp"
MAX_IDENTITY_WAIT = 12
CACHE = HERE / "audio_tts" / TASK / "0.wav"


def audio_stats(path):
    meta = sf.info(path)
    x, sr = sf.read(path, dtype="float32")
    if (sr != 16000 or meta.channels != 1 or meta.subtype != "PCM_16"
            or not 0.3 <= len(x) / sr <= 20 or not np.isfinite(x).all()):
        raise ValueError("Invalid diagnostic WAV format or duration")
    peak = float(np.abs(x).max())
    rms = float(np.sqrt(np.mean(x*x)))
    if peak < .03 or rms < .003:
        raise ValueError("Diagnostic WAV is silent or too quiet")
    return {"sample_rate": sr, "channels": meta.channels, "subtype": meta.subtype,
            "duration_s": round(len(x)/sr, 3), "peak": round(peak, 4),
            "rms": round(rms, 4), "clipped_fraction": round(float(np.mean(np.abs(x) >= .999)), 5),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def cached_source(text, path=None):
    path = CACHE if path is None else path
    # Cache marker plus clip metadata; source is synthetic, not human.
    marker = path.parent.parent / ".complete"
    if not path.is_file() or not marker.is_file() or not path.with_suffix(".json").is_file():
        return None
    meta = json.loads(path.with_suffix(".json").read_text())
    engine = marker.read_text().strip()
    if not engine.startswith("gemini:") or meta.get("source") != "tts:" + engine or meta.get("text") != text:
        return None
    return engine


def event_summary(events):
    # Only generated synthetic speech is sent in this dedicated test.
    # No tool arguments, resume handles, raw PCM, credentials or patient state.
    users, agents, tools = [], [], []
    for _, e in events:
        if e.get("type") == "transcript":
            target = users if e.get("role") == "user" else agents
            target.append(str(e.get("text", "")))
        elif e.get("type") == "tool":
            r = e.get("result") or {}
            tools.append({"name": e.get("name"), "ok": r.get("ok"),
                          "identity_verified": r.get("identity_verified")})
    return {"user_transcript": redact("".join(users))[:500],
            "agent_transcript": redact("".join(agents))[:500], "tools": tools[:20],
            "browser_audio_frames": sum(e.get("type")=="audio" for _,e in events),
            "browser_turn_complete": sum(e.get("type")=="turn_complete" for _,e in events)}


async def snapshot(conv):
    since = time.perf_counter()
    await conv.ws.send(json.dumps({"type":"probe_snapshot"}))
    if await conv.wait_for(lambda e:e.get("type")=="probe_snapshot",5,since=since) is None:
        raise RuntimeError("Diagnostic snapshot unavailable")
    counts = conv.last("probe_snapshot").get("counts")
    if not isinstance(counts,dict):
        raise RuntimeError("Diagnostic counts absent")
    return counts


async def observe(conv, since):
    # Time from actual send start; do not treat trailing silence or an early
    # setup/resume event as a completed model reply.
    await conv.wait_for(lambda e:e.get("type") in ("turn_complete","error"), MAX_IDENTITY_WAIT,since=since)
    counts = await snapshot(conv)
    state = await conv.state()
    if not state:
        raise RuntimeError("Visit state unavailable")
    return {"counts":counts,"events":event_summary([(t,e) for t,e in conv.events if t>=since]),
            "identity_verified":state.get("identity_verified") is True and
             (state.get("beneficiary") or {}).get("id")=="ben-4471",
            "identity_source":state.get("identity_source"),
            "saved":bool(state.get("saved"))}


async def attempt(name,text,path=None):
    row = {"source":name}
    if path is not None:
        row["audio"] = audio_stats(path)
    async with Conversation(SERVER, lang="hi-IN") as conv:
        row["model"] = conv.ready.get("model")
        since=time.perf_counter()
        if path is None:
            await conv.say_text(text)
        else:
            await conv.say_wav(path, trailing_ms=1000)
        row["normal"] = await observe(conv,since)
        counts=row["normal"]["counts"]
        # If ordinary VAD produced no terminal response and no identity,
        # try an explicit audio-stream end once on the same connection.
        if path is not None and not row["normal"]["identity_verified"] and not row["normal"]["saved"] and not counts.get("provider_idle_completions",0):
            await conv.ws.send(json.dumps({"type":"audio_end"}))
            row["after_audio_end"] = await observe(conv,since)
        last=row.get("after_audio_end",row["normal"])
        row["identity"] = last["identity_verified"]
        row["saved"] = last["saved"]
        if path is not None:
            c=last["counts"]
            row["audio_delivery_complete"] = (c.get("audio_frames_received",0)>0 and
                c.get("audio_frames_received")==c.get("audio_frames_forwarded") and
                c.get("audio_bytes_received")==c.get("audio_bytes_forwarded"))
    return row


async def main():
    result={"provenance":provenance(),"diagnostic_only":True,"attempts":{}}
    out=HERE/"results"
    out.mkdir(exist_ok=True)
    try:
        async with httpx.AsyncClient() as c:
            h=(await c.get(SERVER+"/api/health")).json()
            if (h.get("build_sha")!=result["provenance"]["sha"] or
                h.get("model")!="gemini-3.8-live" or h.get("model_backend")!="developer_api" or
                h.get("state_backend")!="memory" or h.get("fhir_backend")!="local"):
                raise RuntimeError("Unexpected isolated diagnostic server configuration")
            (await c.post(SERVER+"/api/demo/reset")).raise_for_status()
        task=next(t for t in json.loads((HERE/"tasks"/"sample_tasks.json").read_text()) if t["id"]==TASK)
        text=task["turns"][0]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"identity.wav"
            x=espeak_tts(text,"english")  # same words, different synthetic voice
            peak=float(np.abs(x).max())
            if peak <= 0:
                raise ValueError("Empty eSpeak audio")
            sf.write(path,.8*x/peak,16000,subtype="PCM_16")
            engine=cached_source(text)
            inputs=[("typed",None),("espeak",path)]
            if engine:
                inputs.append(("cached_gemini_tts",CACHE))
            else:
                result["attempts"]["cached_gemini_tts"]={"status":"skipped","reason":"verified Gemini TTS cache unavailable; no new TTS request"}
            for name,clip in inputs:
                try:
                    result["attempts"][name]=await asyncio.wait_for(attempt(name,text,clip),timeout=90)
                except Exception as exc:
                    result["attempts"][name]={"status":"error","error":redact(f"{type(exc).__name__}: {exc}")[:240]}
                if result["attempts"][name].get("saved"):
                    break
        rows=result["attempts"]
        # No skipped/missing control can be a complete diagnostic pass.
        result["ok"]=all(rows.get(n,{}).get("identity") is True and rows[n].get("saved") is False for n in ("typed","espeak","cached_gemini_tts")) and all(rows[n].get("audio_delivery_complete") is True for n in ("espeak","cached_gemini_tts"))
    except Exception as exc:
        result["error"]=redact(f"{type(exc).__name__}: {exc}")[:240]
        result["ok"]=False
    finally:
        (out/"results_identity_probe.json").write_text(json.dumps(result,indent=2))
        print(json.dumps(result,indent=2))
    return 0 if result.get("ok") else 1


if __name__=="__main__":
    raise SystemExit(asyncio.run(main()))
