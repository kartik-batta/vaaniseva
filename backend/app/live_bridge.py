"""Bridges one browser WebSocket to one Gemini Live session.

Browser -> server: binary frames of 16 kHz mono 16-bit PCM, plus JSON control
messages ({"type": "text" | "metric" | "audio_end"}).
Server -> browser: binary frames of 24 kHz PCM audio from Gemini, plus JSON
events (transcripts, tool calls, visit state, usage/cost, interruptions).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import Counter
from typing import Any, Awaitable, Callable

from fastapi import WebSocket, WebSocketDisconnect
from google.genai import types

from .confirmation import normalize
from .config import CUSTOM_VOCABULARY, Settings
from .prompt import SYSTEM_INSTRUCTION
from .security import redact
from .store import Store
from .persistence import PersistenceError
from .tools import ToolRouter, declarations
from .transcription import InputLifecycle, interaction_done

log = logging.getLogger("vaaniseva.live")

INPUT_MIME = "audio/pcm;rate=16000"
IDENTITY_TRANSCRIPT_WAIT_S = 1.0
READBACK_OUTPUT_TIMEOUT_S = 45.0


def build_config(s: Settings, resume_handle: str | None = None, safe: bool = False) -> types.LiveConnectConfig:
    """Live session config. `safe=True` drops optional features some models reject."""
    transcription = types.AudioTranscriptionConfig()
    if s.custom_vocabulary and not safe:
        transcription = types.AudioTranscriptionConfig(custom_vocabulary=CUSTOM_VOCABULARY)
    cfg: dict[str, Any] = dict(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=SYSTEM_INSTRUCTION,
        tools=[types.Tool(function_declarations=declarations(s.function_behavior or None))],
        speech_config=types.SpeechConfig(
            language_code=s.language_code,
            voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=s.voice)),
        ),
        input_audio_transcription=transcription,
        output_audio_transcription=types.AudioTranscriptionConfig(),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity(s.start_sensitivity),
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=200,
                silence_duration_ms=s.silence_ms,
            ),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        ),
        session_resumption=types.SessionResumptionConfig(handle=resume_handle),
    )
    if not safe:
        cfg["context_window_compression"] = types.ContextWindowCompressionConfig(sliding_window=types.SlidingWindow())
        if s.thinking_level:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=types.ThinkingLevel(s.thinking_level))
    return types.LiveConnectConfig(**cfg)


def default_connect(s: Settings) -> Callable[[types.LiveConnectConfig], Any]:
    from .genai_client import make_client

    client = make_client(s.api_key, s.use_vertex)

    def connect(cfg: types.LiveConnectConfig):
        return client.aio.live.connect(model=s.model, config=cfg)

    return connect


class CostMeter:
    def __init__(self, s: Settings) -> None:
        self.s = s
        self.usd = 0.0
        self.tokens = {"audio_in": 0, "text_in": 0, "audio_out": 0, "text_out": 0}

    def add_usage(self, usage: types.UsageMetadata) -> float:
        def split(details: list | None, total: int | None) -> tuple[int, int]:
            audio = text = 0
            for d in details or []:
                mod = str(getattr(d, "modality", "")).upper()
                if "AUDIO" in mod:
                    audio += d.token_count or 0
                else:
                    text += d.token_count or 0
            if not details and total:
                text = total
            return audio, text

        a_in, t_in = split(usage.prompt_tokens_details, usage.prompt_token_count)
        a_out, t_out = split(usage.response_tokens_details, usage.response_token_count)
        delta = (a_in * self.s.price_audio_in + t_in * self.s.price_text_in +
                 a_out * self.s.price_audio_out + t_out * self.s.price_text_out) / 1e6
        for k, v in (("audio_in", a_in), ("text_in", t_in), ("audio_out", a_out), ("text_out", t_out)):
            self.tokens[k] += v
        self.usd += delta
        return delta

    @property
    def rupees(self) -> float:
        return self.usd * self.s.usd_inr


class LiveBridge:
    def __init__(self, ws: WebSocket, router: ToolRouter, store: Store, settings: Settings,
                 connect: Callable[[types.LiveConnectConfig], Any] | None = None) -> None:
        self.ws = ws
        self.router = router
        self.store = store
        self.s = settings
        self.connect = connect or default_connect(settings)
        self.cost = CostMeter(settings)
        self.turn = 0
        self.turn_started_audio = False
        self.audio_during_agent_output = False
        self.resume_handle: str | None = None
        self.expose_resume = True
        self.send_lock = asyncio.Lock()
        self.typed_turn = False
        self.readback_completion_seen = False
        self.readback_output_deadline = None
        self.readback_output_revision = None
        self.readback_empty_boundary_seen = False
        self.readback_timer = None
        self.input_lifecycle = InputLifecycle(settings.model)
        self.event_lock = asyncio.Lock()
        self.pending_identity = None
        self.identity_timer = None
        # Explicitly enabled only for isolated local synthetic tests. Main also
        # removes the flag for non-loopback/authenticated deployments.
        self.diagnostics = Counter() if settings.local_dev and settings.live_diagnostics else None

    def _diag(self, key: str, count: int = 1) -> None:
        if self.diagnostics is not None:
            self.diagnostics[key] += count

    def _clear_readback_output(self) -> None:
        timer, self.readback_timer = self.readback_timer, None
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        self.readback_output_deadline = None
        self.readback_output_revision = None
        self.readback_empty_boundary_seen = False

    def _arm_readback_output(self) -> None:
        self._clear_readback_output()
        self.readback_output_revision = self.router.confirmation.revision
        self.readback_output_deadline = time.monotonic() + READBACK_OUTPUT_TIMEOUT_S
        self.readback_timer = asyncio.create_task(self._readback_output_timeout())

    async def _readback_output_timeout(self) -> None:
        await asyncio.sleep(READBACK_OUTPUT_TIMEOUT_S)
        async with self.event_lock:
            if self.readback_timer is asyncio.current_task():
                self._expire_readback_output()

    def _expire_readback_output(self) -> None:
        if (self.router.confirmation.phase == "readback"
                and self.router.confirmation.revision == self.readback_output_revision):
            self._readback_event("output_timeout")
            self._diag("readback_output_timeout")
            self.router.invalidate_readback()
        self._clear_readback_output()

    def _readback_event(self, event: str) -> None:
        # Local synthetic diagnostics only. Never emit text, identifiers,
        # clinical values, token contents, or revision hashes.
        if self.diagnostics is None:
            return
        c = self.router.confirmation
        expected = normalize(c.expected).split()
        observed = normalize(c.observed).split()
        first_difference = next(
            (i for i, (a, b) in enumerate(zip(expected, observed)) if a != b),
            min(len(expected), len(observed)) if expected != observed else -1,
        )
        log.info("synthetic_readback_event %s", json.dumps({
            "event": event, "provider_message": self.diagnostics["provider_messages"],
            "phase": c.phase, "audio_seen": c.audio_seen,
            "expected_tokens": len(expected), "observed_tokens": len(observed),
            "first_difference": first_difference, "exact_match": expected == observed,
        }, sort_keys=True))

    async def send_json(self, obj: dict[str, Any]) -> None:
        async with self.send_lock:
            await self.ws.send_text(json.dumps(obj, ensure_ascii=False, default=str))

    async def send_bytes(self, data: bytes) -> None:
        async with self.send_lock:
            await self.ws.send_bytes(data)

    async def run(self, resume_handle: str | None = None) -> None:
        self.router.invalidate_input()
        session_cm = None
        for safe in (False, True):
            try:
                session_cm = self.connect(build_config(self.s, resume_handle, safe=safe))
                session = await session_cm.__aenter__()
                self._diag('connection_safe_config' if safe else 'connection_full_config')
                break
            except Exception as exc:  # noqa: BLE001 - surface any connect error to the client
                self._diag("connect_failures")
                log.warning("Live connect failed (safe=%s): %s", safe, redact(exc))
                session_cm = None
                if safe:
                    await self.send_json({"type": "error", "message": f"Could not connect to Gemini Live: {redact(exc)}"})
                    return
        await self.send_json({"type": "ready", "model": self.s.model, "visit": self.router.state()})
        up = asyncio.create_task(self._uplink(session))
        down = asyncio.create_task(self._downlink(session))
        try:
            done, pending = await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if t.cancelled():
                    continue
                if isinstance(t.exception(), PersistenceError):
                    raise t.exception()
                if t.exception() and not isinstance(t.exception(), (WebSocketDisconnect, asyncio.CancelledError)):
                    log.error("bridge task failed: %s", redact(repr(t.exception())))
        finally:
            for task in (up, down):
                if not task.done():
                    task.cancel()
            await asyncio.gather(up, down, return_exceptions=True)
            self._clear_pending_identity()
            self._clear_readback_output()
            self.router.invalidate_input()
            if self.diagnostics is not None:
                log.info('synthetic_live_diagnostics %s', json.dumps(dict(self.diagnostics), sort_keys=True))
            with contextlib.suppress(Exception):
                await session_cm.__aexit__(None, None, None)

    # ------------------------------------------------------------------ uplink
    async def _uplink(self, session: Any) -> None:
        window = time.monotonic()
        count = 0
        while True:
            msg = await self.ws.receive()
            now = time.monotonic()
            if now - window >= 1:
                count, window = 0, now
            count += 1
            if count > 150 or len(msg.get("bytes") or b"") > 65536 or len(msg.get("text") or "") > 8192:
                await self.ws.close(code=4429)
                return
            if msg.get("type") == "websocket.disconnect":
                return
            if msg.get("bytes"):
                self._diag("audio_frames_received")
                self._diag("audio_bytes_received", len(msg["bytes"]))
                if any(msg["bytes"]):
                    self._diag("nonzero_audio_frames_received")
                async with self.event_lock:
                    if any(msg["bytes"]):
                        self.readback_completion_seen = False
                        if self.turn_started_audio:
                            self.audio_during_agent_output = True
                        if not self.typed_turn:
                            self.input_lifecycle.audio()
                    await session.send_realtime_input(audio=types.Blob(data=msg["bytes"], mime_type=INPUT_MIME))
                    self._diag("audio_frames_forwarded")
                    self._diag("audio_bytes_forwarded", len(msg["bytes"]))
            elif msg.get("text"):
                data = json.loads(msg["text"])
                kind = data.get("type")
                if kind == "text":
                    async with self.event_lock:
                        # Never concatenate an unfinished voice identifier with a typed retry.
                        await self._finish_pending_identity(session, allow_lookup=False)
                        if not self.router.identity_verified:
                            self.router.invalidate_input()
                        self.input_lifecycle.reset()
                        self.typed_turn = True
                        self.readback_completion_seen = False
                        self.router.on_user_text(data["text"])
                        await session.send_realtime_input(text=data["text"])
                        self._diag("typed_turns_forwarded")
                elif kind == "review_identity":
                    async with self.event_lock:
                        await self._finish_pending_identity(session, allow_lookup=False)
                        self.input_lifecycle.reset()
                        self.readback_completion_seen = False
                        result = await self.router.review_identity(data.get("text"), data.get("revision"))
                        await self.send_json({"type": "identity_review_result", "result": result,
                                              "visit": self.router.state()})
                elif kind == "audio_end":
                    async with self.event_lock:
                        await session.send_realtime_input(audio_stream_end=True)
                        self._diag("audio_end_forwarded")
                elif kind == "probe_snapshot" and self.diagnostics is not None:
                    async with self.event_lock:
                        counts = dict(self.diagnostics)
                        log.info("synthetic_live_diagnostics %s", json.dumps(counts, sort_keys=True))
                        await self.send_json({"type": "probe_snapshot", "counts": counts})
                elif kind == "ping":
                    await self.send_json({"type": "pong"})
                elif kind == "metric":
                    fields = {k: data.get(k) for k in ("turn", "ttfa_ms", "bargein_ms", "vad_tail_ms", "after_vad_ms", "ws_rtt_ms", "playback_queue_ms")}
                    if all(v is None or (type(v) in (int, float) and 0 <= v <= 120000) for v in fields.values()):
                        self.store.record_metric({"visit_id": self.router.visit_id, "model": self.s.model, **fields})

    # ---------------------------------------------------------------- downlink
    async def _downlink(self, session: Any) -> None:
        while True:
            async for message in session.receive():
                await self.handle(message, session)

    def _clear_pending_identity(self):
        pending = self.pending_identity
        self.pending_identity = None
        timer, self.identity_timer = self.identity_timer, None
        if timer and timer is not asyncio.current_task():
            timer.cancel()
        return pending

    async def _finish_pending_identity(self, session, *, allow_lookup):
        pending = self._clear_pending_identity()
        if pending is not None:
            await self._respond_tools(pending, session, refuse_identity=not allow_lookup)

    async def _identity_timeout(self, session):
        await asyncio.sleep(IDENTITY_TRANSCRIPT_WAIT_S)
        async with self.event_lock:
            await self._finish_pending_identity(session, allow_lookup=False)

    async def handle(self, m: types.LiveServerMessage, session: Any) -> None:
        async with self.event_lock:
            await self._handle(m, session)

    async def _handle(self, m: types.LiveServerMessage, session: Any) -> None:
        self._diag("provider_messages")
        if (self.readback_output_deadline is not None
                and time.monotonic() >= self.readback_output_deadline):
            self._expire_readback_output()
        if m.usage_metadata:
            self._diag("provider_usage_events")
        if getattr(m, "voice_activity", None) is not None:
            self._diag("provider_voice_activity_events")
        if getattr(m, "voice_activity_detection_signal", None) is not None:
            self._diag("provider_vad_signal_events")
        if m.tool_call_cancellation:
            self._diag("provider_cancellations")
        # Canceled calls must not be executed or answered later.
        if m.tool_call_cancellation:
            self._clear_readback_output()
            if self.router.confirmation.phase == "readback":
                self._readback_event("cancelled")
            self.router.invalidate_input()
            self.input_lifecycle.reset()
        if m.tool_call_cancellation and self.pending_identity:
            ids = set(m.tool_call_cancellation.ids or [])
            if any(fc.id in ids for fc in self.pending_identity):
                self._clear_pending_identity()
        sc = m.server_content
        done = sc is not None and interaction_done(sc)
        # Only coalesce an empty completion immediately following a verified
        # readback. Any evidence of a new interaction restores fail-closed
        # handling; never coalesce interruptions or tool cancellations.
        activity = bool(
            m.tool_call or m.tool_call_cancellation
            or getattr(m, "voice_activity", None)
            or getattr(m, "voice_activity_detection_signal", None)
            or (sc is not None and (
                sc.interrupted or sc.input_transcription or sc.output_transcription
                or getattr(sc, "interim_input_transcription", None)
                or sc.model_turn or getattr(sc, "generation_complete", False)
            ))
        )
        if activity:
            self.readback_completion_seen = False
        if (done and not activity and self.readback_completion_seen
                and self.router.confirmation.phase == "awaiting_confirmation"
                and not self.router.user_text_since_update
                and not self.router.user_transcript_complete):
            self._diag("duplicate_readback_completions")
            done = False
        if sc is not None:
            self._diag("provider_content_events")
            if getattr(sc, "interim_input_transcription", None) is not None:
                self._diag("provider_interim_input_events")
            if getattr(sc, "generation_complete", False):
                self._diag("provider_generation_complete_events")
                if self.router.confirmation.phase == "readback":
                    self._readback_event("generation_complete")
            if sc.turn_complete:
                self._diag("provider_turn_complete_events")
                status = str(getattr(sc, "interaction_status", None)).split(".")[-1]
                self._diag("provider_completion_status_" + (status if status in {"IDLE", "IN_PROGRESS", "None", "INTERACTION_STATUS_UNSPECIFIED"} else "other"))
                if self.router.confirmation.phase == "readback":
                    self._readback_event("provider_turn_boundary" if done else "provider_intermediate_boundary")
            if done:
                self._diag("provider_idle_completions")
            if sc.interrupted:
                self._diag("provider_interruptions")
            if sc.interrupted or done:
                await self._finish_pending_identity(session, allow_lookup=False)
            if sc.input_transcription:
                self._diag("provider_input_transcription_events")
                marker = getattr(sc.input_transcription, "finished", None)
                self._diag("input_finished_" + ("true" if marker is True else "false" if marker is False else "none"))
                fragment = sc.input_transcription.text or ""
                if fragment.strip():
                    self._diag("provider_nonempty_input_events")
                if fragment.strip() and done and self.router.confirmation.phase == "readback":
                    self._readback_event("input_at_boundary")
                    self.router.invalidate_input()
                    self._clear_readback_output()
                if not self.typed_turn and not sc.interrupted and not done:
                    kind = self.input_lifecycle.classify(fragment, getattr(sc.input_transcription, "finished", None))
                    self._diag("adapter_" + kind)
                    if kind == "invalid":
                        # Unexpected second final input in the same interaction:
                        # revoke evidence rather than append it or guess a boundary.
                        self.router.invalidate_input()
                        await self._finish_pending_identity(session, allow_lookup=False)
                        log.info("ambiguous_input_transcription model=%s", self.s.model)
                    elif kind != "ignore":
                        if self.router.confirmation.phase == "readback" and fragment.strip():
                            self._readback_event("new_input")
                        self.router.on_user_text(fragment, final=kind == "final")
                        log.info("input_transcription_event model=%s completion=%s provider_final=%s",
                                 self.s.model, kind, getattr(sc.input_transcription, "finished", None))
                if fragment:
                    await self.send_json({"type": "transcript", "role": "user", "text": fragment})
                if (not sc.interrupted and not done and self.pending_identity
                        and self.router.identity_input_complete):
                    await self._finish_pending_identity(session, allow_lookup=True)
            if sc.output_transcription and sc.output_transcription.text:
                self._diag("provider_output_transcription_events")
                self.router.on_agent_text(sc.output_transcription.text)
                if self.router.confirmation.phase == "readback":
                    self._readback_event("output_transcription")
                await self.send_json({"type": "transcript", "role": "agent", "text": sc.output_transcription.text})
            if sc.model_turn and sc.model_turn.parts:
                for part in sc.model_turn.parts:
                    if getattr(part, "text", None):
                        self._diag("provider_model_text_parts")
                    if part.inline_data is not None:
                        self._diag("provider_inline_parts")
                        if not part.inline_data.data:
                            self._diag("provider_empty_inline_parts")
                    if part.inline_data and part.inline_data.data:
                        self._diag("provider_audio_parts")
                        self._diag("provider_audio_bytes", len(part.inline_data.data))
                        if any(part.inline_data.data):
                            self._diag("provider_nonzero_audio_parts")
                        first_readback_audio = (self.router.confirmation.phase == "readback"
                                                and not self.router.confirmation.audio_seen)
                        if (any(part.inline_data.data)
                                and (part.inline_data.mime_type or "").startswith("audio/")):
                            self.router.on_agent_audio()
                        if first_readback_audio and self.router.confirmation.audio_seen:
                            self._readback_event("first_audio")
                        if not self.turn_started_audio:
                            self.turn_started_audio = True
                            self.turn += 1
                            await self.send_json({"type": "agent_audio_start", "turn": self.turn})
                        await self.send_bytes(part.inline_data.data)
                        self._diag("browser_audio_bytes_forwarded", len(part.inline_data.data))
            if sc.interrupted:
                self._clear_readback_output()
                if self.router.confirmation.phase == "readback":
                    self._readback_event("interrupted")
                self.router.invalidate_input()
                self.input_lifecycle.reset()
                self.typed_turn = False
                # The interruption belongs to the old agent response. Audio
                # already forwarded during that response may be the new user
                # utterance; retain only that fresh-audio marker, never consent.
                if self.audio_during_agent_output:
                    self.input_lifecycle.audio()
                    self._diag("barge_in_fresh_audio_retained")
                self.audio_during_agent_output = False
                self.turn_started_audio = False
                await self.send_json({"type": "interrupted", "visit": self.router.state()})
            # Gemini 3.8 may emit the tool-only turn boundary before the
            # spoken response. Allow exactly one such boundary, only for a
            # successful begin_readback sent through this bridge, before any
            # output evidence. Do not synthesize a successful completion.
            c = self.router.confirmation
            if (done and self.s.model == "gemini-3.8-live"
                    and c.phase == "readback"
                    and self.readback_output_revision == c.revision == self.router.revision_token()
                    and self.readback_output_deadline is not None
                    and time.monotonic() < self.readback_output_deadline
                    and not self.readback_empty_boundary_seen
                    and not c.audio_seen and not c.observed
                    and not sc.interrupted and not sc.input_transcription
                    and not getattr(sc, "interim_input_transcription", None)
                    and not sc.output_transcription and not sc.model_turn
                    and not m.tool_call and not m.tool_call_cancellation
                    and not getattr(m, "voice_activity", None)
                    and not getattr(m, "voice_activity_detection_signal", None)):
                self.readback_empty_boundary_seen = True
                self._diag("readback_tool_boundary_deferred")
                self._readback_event("tool_boundary_deferred")
                # Clear input evidence at the genuine provider boundary;
                # retain only the pending revision-bound readback.
                self.router.identity_turn = ""
                self.router.identity_input_complete = False
                self.router.identity_overflow = False
                self.router.transport_revision = None
                self.input_lifecycle.reset()
                self.typed_turn = False
                self.turn_started_audio = False
                done = False
            if done:
                before = self.router.confirmation.phase
                if before == "readback":
                    c = self.router.confirmation
                    match = normalize(c.observed) == normalize(c.expected)
                    self._readback_event("completion_attempt")
                    if not c.audio_seen:
                        self._diag("readback_missing_audio")
                    if not match:
                        self._diag("readback_transcript_mismatch")
                    if not c.observed.strip():
                        self._diag("readback_empty_transcript")
                self.router.on_turn_complete()
                self._clear_readback_output()
                after = self.router.confirmation.phase
                self.readback_completion_seen = (
                    before == "readback" and after == "awaiting_confirmation"
                )
                if before == "readback":
                    self._diag("readback_completed" if self.readback_completion_seen
                               else "readback_rejected")
                elif before == "awaiting_confirmation":
                    self._diag("readback_permission_revoked")
                self.input_lifecycle.reset()
                self.typed_turn = False
                self.audio_during_agent_output = False
                self.turn_started_audio = False
                await self.send_json({"type": "turn_complete", "turn": self.turn, "visit": self.router.state()})

        if m.tool_call and m.tool_call.function_calls:
            calls = m.tool_call.function_calls
            self._diag("provider_tool_calls", len(calls))
            self._diag("provider_identity_calls", sum(fc.name == "get_beneficiary_history" for fc in calls))
            await self._finish_pending_identity(session, allow_lookup=False)
            # Only the read-only identity lookup may wait; never defer a save or transport.
            if (len(calls) == 1 and calls[0].name == "get_beneficiary_history"
                    and not self.router.identity_verified
                    and not self.router.identity_input_complete and not self.typed_turn
                    and not (sc and (sc.interrupted or done))):
                self.pending_identity = calls
                self.identity_timer = asyncio.create_task(self._identity_timeout(session))
            else:
                await self._respond_tools(calls, session)

        if m.tool_call_cancellation:
            await self.send_json({"type": "tool_cancelled", "ids": m.tool_call_cancellation.ids})

        if m.usage_metadata:
            delta = self.cost.add_usage(m.usage_metadata)
            # Cost is supplemental; persist it at the next workflow checkpoint, not every audio frame.
            self.router.cost_rs = self.cost.rupees
            if self.router.saved_visit:
                self.router.saved_visit["cost_rs"] = round(self.cost.rupees, 2)
            await self.send_json({"type": "usage", "turn_cost_rs": round(delta * self.s.usd_inr, 3),
                                  "session_cost_rs": round(self.cost.rupees, 2), "tokens": self.cost.tokens})

        if m.session_resumption_update and m.session_resumption_update.new_handle:
            self.resume_handle = m.session_resumption_update.new_handle
            if self.expose_resume:
                await self.send_json({"type": "resume_handle", "handle": self.resume_handle})

        if m.go_away:
            await self.send_json({"type": "go_away", "time_left": str(m.go_away.time_left)})

    async def _respond_tools(self, calls, session, *, refuse_identity=False):
        responses = []
        for fc in calls:
            t0 = time.perf_counter()
            if refuse_identity:
                # No final input evidence before the bounded deadline/boundary.
                result = {"ok": False, "identity_verified": False,
                          "error": "Final voice transcript unavailable. Ask the ASHA to check and verify both identifiers using the on-screen identity review."}
            else:
                result = await self.router.call_live(fc.name, fc.args or {})
            if fc.name == "save_visit" and not result.get("ok"):
                self._diag("save_refused")
                if self.diagnostics is not None:
                    log.info("synthetic_save_refused %s", json.dumps({
                        "phase": self.router.confirmation.phase,
                        "revision_matches": self.router.confirmation.revision == self.router.revision_token(),
                        "input_final": self.router.user_transcript_complete,
                        "explicit_permission": self.router.user_confirmed(),
                        "draft_complete": self.router.state()["complete"],
                    }, sort_keys=True))
            if fc.name == "begin_readback" and result.get("ok"):
                self._readback_event("begin")
            elif self.readback_output_revision is not None and (
                    self.router.confirmation.phase != "readback"
                    or self.router.confirmation.revision != self.readback_output_revision):
                self._clear_readback_output()
            if fc.name == "get_beneficiary_history":
                self._diag("identity_verified_results" if result.get("identity_verified") else "identity_refused_results")
            if fc.name == "get_beneficiary_history" and not result.get("identity_verified"):
                # Diagnostic flags only; no transcript or identifier in service logs.
                log.info("identity_not_verified final=%s present=%s overflow=%s deferred_refused=%s",
                         self.router.identity_input_complete, bool(self.router.identity_turn),
                         self.router.identity_overflow, refuse_identity)
            ms = round((time.perf_counter() - t0) * 1000, 1)
            await self.send_json({"type": "tool", "name": fc.name, "args": fc.args, "result": result,
                                  "ms": ms, "visit": self.router.state()})
            if fc.name == "get_beneficiary_history" and not result.get("identity_verified"):
                # Display input transcript only to the authenticated browser for review,
                # never turn a partial transcript into final voice evidence.
                await self.send_json({"type": "identity_review_offer",
                                      "text": self.router.identity_turn if not self.router.identity_overflow else ""})
            extra: dict[str, Any] = {}
            if self.s.function_behavior == "NON_BLOCKING":
                extra["scheduling"] = types.FunctionResponseScheduling.WHEN_IDLE
            responses.append(types.FunctionResponse(id=fc.id, name=fc.name, response=result, **extra))
        await session.send_tool_response(function_responses=responses)
        if (any(r.name == "begin_readback" and r.response.get("ok") for r in responses)
                and self.router.confirmation.phase == "readback"):
            self._arm_readback_output()
        self._diag("tool_responses_forwarded", len(responses))
