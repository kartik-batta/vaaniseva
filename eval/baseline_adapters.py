"""Isolated evaluation adapters. Shared clinical router; never production endpoints."""
from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import tempfile
import time
import uuid
from dataclasses import replace
from pathlib import Path

import numpy as np
import soundfile as sf
from google.genai import types

from app.config import Settings
from app.genai_client import make_client
from app.live_bridge import LiveBridge, default_connect
from app.store import Store
from app.tools import ToolRouter, declarations
from app.prompt import SYSTEM_INSTRUCTION
from baseline_protocol import BASELINE_PROMPT, BUDGET, LANGUAGES
from run_eval import LANG, wait_turn, stream_wav
from synth_audio import resample


class BudgetRouter(ToolRouter):
    def __init__(self, store):
        super().__init__(store, visit_id="compare-" + uuid.uuid4().hex)
        self.tool_count = 0
        self.budget_exhausted = False
        self.allowed = {d.name for d in declarations()}

    async def call(self, name, args):
        self.tool_count += 1
        if self.tool_count > BUDGET["tool_calls"]:
            self.budget_exhausted = True
            return {"ok": False, "error": "evaluation tool budget exhausted"}
        if name not in self.allowed:
            return {"ok": False, "error": "tool not allowed"}
        return await super().call(name, args)


class Loopback:
    """In-process equivalent of browser WebSocket frames, not a network benchmark."""
    def __init__(self):
        self.uplink = asyncio.Queue()
        self.downlink = asyncio.Queue()
        self.usage = []
        self.output_bytes = 0
        self.failure = None

    async def receive(self):
        return await self.uplink.get()

    async def send(self, data):
        await self.uplink.put({"bytes" if isinstance(data, bytes) else "text": data, "type": "websocket.receive"})

    async def send_text(self, data):
        evt = json.loads(data)
        if evt["type"] == "usage":
            self.usage.append(evt)
        await self.downlink.put(data)

    async def send_bytes(self, data):
        self.output_bytes += len(data)
        if self.output_bytes > BUDGET["output_audio_bytes_per_turn"]:
            self.failure = "output audio budget exhausted"
            raise RuntimeError(self.failure)
        await self.downlink.put(data)

    async def recv(self):
        return await self.downlink.get()

    async def close(self, code=1000):
        await self.downlink.put(json.dumps({"type": "error", "message": f"bridge closed {code}"}))


def snapshot(router, store):
    state = router.state()
    return {"state": state, "dash": store.dashboard(),
            "bundle": next((b for b in store.fhir.search("Bundle") if b["id"] == state.get("bundle_id")), None),
            "ledger": [e for e in store.incentives if e["visit_id"] == router.visit_id],
            "save_events": [e for e in store.audit if e.get("visit_id") == router.visit_id and e["action"] == "visit_saved"]}


def arm_settings(settings, task, arm):
    # Same voice/model/VAD/tool behavior. Remove only the stated features.
    return replace(settings, language_code=LANG[task["language"]],
                   custom_vocabulary=settings.custom_vocabulary if arm == "vaaniseva" else False,
                   state_backend="memory", fhir_backend="local")


async def native(router, store, task, paths, settings, arm, evidence, connect_factory=default_connect):
    s = arm_settings(settings, task, arm)
    connect = connect_factory(s)
    cfg_changes = []
    def wrapped(cfg):
        if arm == "vanilla-live":
            cfg = cfg.model_copy(update={"system_instruction": BASELINE_PROMPT})
        # Record requested vs fallback effective config without copying secret data.
        cfg_changes.append({"custom_vocabulary": bool(getattr(cfg.input_audio_transcription, "custom_vocabulary", None)),
                            "prompt": "minimal" if arm == "vanilla-live" else "full",
                            "compression": cfg.context_window_compression is not None})
        return connect(cfg)
    ws = Loopback()
    bridge = LiveBridge(ws, router, store, s, connect=wrapped)
    runner = asyncio.create_task(bridge.run())
    try:
        ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=30))
        if ready.get("type") != "ready":
            raise RuntimeError("native session not ready")
        for path in paths:
            ws.output_bytes = 0
            boundary = {}
            # Reader starts before playback: allow clip duration in addition to end-of-input budget.
            reader = asyncio.create_task(wait_turn(ws, timeout=BUDGET["turn_timeout_s"] + sf.info(path).duration, boundary=boundary))
            try:
                await stream_wav(ws, path, boundary)
                response = await reader
                evidence["timings"].append(response["first_audio_ms"])
                if not response.get("completed") or ws.failure or router.budget_exhausted:
                    raise RuntimeError("native turn failed or budget exhausted")
            finally:
                if not reader.done():
                    reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            # Include follow-up usage, not follow-up audio in latency.
            while not (await wait_turn(ws, timeout=2.5))["timeout"]:
                if ws.failure or router.budget_exhausted:
                    raise RuntimeError("native follow-up exceeded budget")
    finally:
        await ws.uplink.put({"type": "websocket.disconnect"})
        try:
            await asyncio.wait_for(runner, timeout=5)
        except Exception:
            runner.cancel()
        finally:
            await asyncio.gather(runner, return_exceptions=True)
        evidence["configs"] = cfg_changes
        evidence["tokens"] = dict(bridge.cost.tokens)
        evidence["estimated_model_cost_usd"] = bridge.cost.usd if ws.usage else None
        evidence["usage_events"] = len(ws.usage)
        evidence["model"] = s.model
        evidence["fallback_connect"] = len(cfg_changes) > 1


class IndicCTC:
    """Approved local sherpa-onnx NeMo-CTC export; no trust_remote_code."""
    def __init__(self, manifest):
        import sherpa_onnx
        self.models = {lang: sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
            model=row["model"], tokens=row["tokens"], num_threads=2, sample_rate=16000,
            decoding_method="greedy_search", provider="cpu") for lang,row in manifest.items()}

    def transcribe(self, path, lang):
        audio, sr = sf.read(path, dtype="float32")
        if sr != 16000 or audio.ndim != 1:
            raise ValueError("16 kHz mono required")
        recognizer = self.models[lang]
        stream = recognizer.create_stream()
        stream.accept_waveform(sr, audio)
        recognizer.decode_stream(stream)
        return stream.result.text.strip()


async def local_tts(text, language):
    exe = shutil.which("espeak-ng")
    if not exe:
        raise RuntimeError("install espeak-ng")
    voice = {"hi": "hi", "ta": "ta"}[language]
    # No shell; text is stdin, not command options.
    proc = await asyncio.create_subprocess_exec(exe, "-v", voice, "--stdin", "--stdout",
                                               stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                               stderr=asyncio.subprocess.DEVNULL)
    try:
        data, _ = await asyncio.wait_for(proc.communicate(text.encode()), timeout=20)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        raise RuntimeError("TTS failed")
    import io
    audio, sr = sf.read(io.BytesIO(data), dtype="float32")
    pcm = (np.clip(resample(audio, sr, 24000), -1, 1)*32767).astype("<i2").tobytes()
    if not pcm or len(pcm) > BUDGET["output_audio_bytes_per_turn"]:
        raise RuntimeError("empty or oversized TTS result")
    return pcm


async def text_turn(client, model, history, router, transcript, evidence, rates, lang, tts=local_tts):
    router.on_user_text(transcript)
    history.append(types.Content(role="user", parts=[types.Part.from_text(text=transcript)]))
    cfg = types.GenerateContentConfig(system_instruction=BASELINE_PROMPT,
        tools=[types.Tool(function_declarations=declarations())],
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        max_output_tokens=BUDGET["text_max_output_tokens"])
    for _ in range(BUDGET["text_model_calls_per_turn"]):
        response = await client.aio.models.generate_content(model=model, contents=history, config=cfg)
        usage = response.usage_metadata
        if usage and usage.prompt_token_count is not None and usage.candidates_token_count is not None:
            evidence["tokens"]["text_in"] += usage.prompt_token_count
            evidence["tokens"]["text_out"] += usage.candidates_token_count + (getattr(usage, "thoughts_token_count", 0) or 0)
            evidence["usage_events"] += 1
        else:
            evidence["missing_usage"] = True
        if not response.candidates or not response.candidates[0].content:
            raise RuntimeError("text model returned no candidate")
        content = response.candidates[0].content
        history.append(content)
        parts = content.parts or []
        calls = [p.function_call for p in parts if p.function_call is not None]
        if calls:
            answers = []
            for call in calls:
                result = await router.call(call.name, call.args or {})
                if router.budget_exhausted:
                    raise RuntimeError("tool budget exhausted")
                answers.append(types.Part.from_function_response(name=call.name, response=result))
            history.append(types.Content(role="user", parts=answers))
            continue
        text = "".join(p.text for p in parts if p.text and not getattr(p, "thought", False))
        if not text.strip():
            raise RuntimeError("text model returned no speech")
        audio = await tts(text, lang)
        # Only actual rendered audio can finish the router readback; no injected expected text.
        if not audio or len(audio) > BUDGET["output_audio_bytes_per_turn"]:
            raise RuntimeError("TTS returned empty or oversized audio")
        router.on_agent_text(text)
        router.on_agent_audio()
        router.on_turn_complete()
        return
    raise RuntimeError("text model turn budget exhausted")


async def cascade(router, task, paths, settings, asr, text_model, rates, evidence, client=None, tts=local_tts):
    client = client or make_client(settings.api_key, settings.use_vertex)
    lang = LANGUAGES[task["language"]]
    history = []
    evidence["model"] = text_model
    evidence["tokens"] = {"text_in": 0, "text_out": 0}
    evidence["usage_events"] = 0
    evidence["missing_usage"] = False
    try:
        for path in paths:
            # Account for acquisition time equally in the per-task wall-clock budget.
            await asyncio.sleep(sf.info(path).duration)
            async def turn():
                # Whole utterance is available at end-of-clip; include ASR, LLM and actual TTS.
                start = time.perf_counter()
                # Same nominal end-of-utterance wait as the native replay. This is still
                # oracle segmentation, not streaming ASR/VAD or real microphone latency.
                await asyncio.sleep(.8)
                transcript = await asyncio.to_thread(asr.transcribe, path, lang)
                if not transcript:
                    raise RuntimeError("empty ASR transcript")
                await text_turn(client, text_model, history, router, transcript, evidence, rates, lang, tts)
                evidence["timings"].append(round((time.perf_counter()-start)*1000))
            await asyncio.wait_for(turn(), timeout=BUDGET["turn_timeout_s"])
    finally:
        if evidence["usage_events"] and not evidence["missing_usage"]:
            evidence["estimated_model_cost_usd"] = sum(evidence["tokens"][k]*rates[k] for k in ("text_in","text_out"))/1e6


async def execute(task, paths, arm, settings, *, asr=None, text_model=None, rates=None, native_fn=native, cascade_fn=cascade):
    """Every arm receives a fresh synthetic store and identical allowed tools."""
    evidence = {"timings": [], "estimated_model_cost_usd": None, "tokens": {}, "usage_events": 0, "model": None}
    start = time.perf_counter()
    error = None
    with tempfile.TemporaryDirectory(prefix="vs33-") as tmp:
        store = Store(Path(tmp))
        router = BudgetRouter(store)
        try:
            if arm == "indic-cascade":
                await asyncio.wait_for(cascade_fn(router, task, paths, settings, asr, text_model, rates, evidence),
                                       timeout=BUDGET["task_timeout_s"])
            else:
                await asyncio.wait_for(native_fn(router, store, task, paths, settings, arm, evidence),
                                       timeout=BUDGET["task_timeout_s"])
        except Exception as exc:
            # Do not leak transcript, auth or model response in result artifacts.
            error = type(exc).__name__
        out = snapshot(router, store)
        evidence.update(error=error, tool_calls=router.tool_count, budget_exhausted=router.budget_exhausted,
                        wall_seconds=time.perf_counter()-start)
        return out, evidence
