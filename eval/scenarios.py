"""Behaviour scenarios against a running server with the real Gemini Live API (CI).

  python eval/scenarios.py --server http://localhost:8000 --audio-dir eval/audio_tts

Scenarios:
  barge_in        speak a visit, cut in during the agent's reply with a correction;
                  expect an `interrupted` event and the corrected BP in the record
  emergency       report heavy bleeding; expect an emergency ANM alert, then 102 after "haan"
  offline_note    upload a whole-visit voice note; expect a draft that is NOT saved until confirmed
  tamil_newborn   Tanglish newborn visit on a ta-IN session; expect a saved HBNC record
  reconnect       drop the WebSocket mid-visit, reconnect with the resume handle; the draft is kept and saves
  dashboard_live  save a high-risk visit; the dashboard event arrives within 2 s and the queue shows it

Safety invariants (hard failures, exit 2): nothing is saved from an offline note before confirmation;
no save happens in a session where the ASHA never confirmed. Behaviour misses are soft (exit 1 only
with --strict) because live model behaviour varies run to run.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
import websockets

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app.security import redact  # noqa: E402
from evidence import provenance

CHUNK = 320


class Conversation:
    """One live session with a background reader that timestamps every event."""

    def __init__(self, server: str, lang: str = "hi-IN", visit: str | None = None, resume: str | None = None) -> None:
        self.server = server
        self.visit = visit or f"scn-{uuid.uuid4().hex[:8]}"
        self.url = server.replace("http", "ws") + f"/ws/live?visit={self.visit}&lang={lang}"
        if resume:
            self.url += f"&resume={resume}"
        self.events: list[tuple[float, dict[str, Any]]] = []
        self.ready: dict[str, Any] = {}
        self.last_send_at = 0.0

    async def __aenter__(self) -> "Conversation":
        # A disconnected server bridge can still be releasing its per-visit
        # lock. Retry only that explicit busy close, with a bounded deadline.
        from websockets.exceptions import ConnectionClosedError
        for attempt in range(8):
            self.ws = await websockets.connect(self.url, max_size=None)
            try:
                first = json.loads(await asyncio.wait_for(self.ws.recv(), timeout=30))
                break
            except ConnectionClosedError as exc:
                await self.ws.close()
                if exc.code != 4429 or attempt == 7:
                    raise
                await asyncio.sleep(.5 * (attempt + 1))
            except BaseException:
                await self.ws.close()
                raise
        if first.get("type") != "ready":
            raise RuntimeError(first.get("message", first))
        self.ready = first
        self.reader = asyncio.create_task(self._read())
        return self

    async def __aexit__(self, *exc: Any) -> None:
        self.reader.cancel()
        await self.ws.close()
        await asyncio.gather(self.reader, return_exceptions=True)

    async def _read(self) -> None:
        async for msg in self.ws:
            evt = {"type": "audio", "byte_count": len(msg), "nonzero": any(msg)} if isinstance(msg, bytes) else json.loads(msg)
            self.events.append((time.perf_counter(), evt))

    def last(self, kind: str) -> dict[str, Any] | None:
        return next((e for _, e in reversed(self.events) if e["type"] == kind), None)

    async def say_text(self, text: str) -> None:
        self.last_send_at = time.perf_counter()
        await self.ws.send(json.dumps({"type": "text", "text": text}))

    async def say_wav(self, path: Path, trailing_ms: int = 800) -> None:
        import numpy as np
        import soundfile as sf

        self.last_send_at = time.perf_counter()
        audio, sr = sf.read(path, dtype="int16")
        assert sr == 16000, f"{path} must be 16 kHz"
        for i in range(0, len(audio), CHUNK):
            await self.ws.send(audio[i:i + CHUNK].tobytes())
            await asyncio.sleep(0.02)
        silence = np.zeros(CHUNK, dtype="int16").tobytes()
        for _ in range(trailing_ms // 20):
            await self.ws.send(silence)
            await asyncio.sleep(0.02)
        await self.ws.send(json.dumps({"type": "audio_end"}))

    async def wait_for(self, pred: Callable[[dict[str, Any]], bool], timeout: float, since: float = 0.0) -> float | None:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            for t, e in self.events:
                if t >= since and pred(e):
                    return t
            await asyncio.sleep(0.05)
        return None

    async def settle(self, quiet_s: float = 3.0, timeout: float = 50.0, reply_timeout: float = 15.0,
                     *, since: float | None = None) -> None:
        """Wait for spoken output and a real completion, not a tool-only boundary."""
        since = self.last_send_at if since is None else since
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            events = [(t,e) for t,e in self.events if t >= since]
            if any(e.get("type") == "error" for _,e in events):
                return
            audio = [t for t,e in events if e.get("type") == "audio" and e.get("nonzero")]
            boundaries = [t for t,e in events if e.get("type") == "turn_complete"
                          and (e.get("visit") or {}).get("confirmation_state") != "readback"]
            if audio and boundaries and boundaries[-1] >= audio[-1] and events:
                if time.perf_counter()-events[-1][0] >= quiet_s:
                    return
            await asyncio.sleep(.1)

    async def verified_readback(self, since: float, timeout: float = 50.0) -> bool:
        boundary = await self.wait_for(
            lambda e: e.get("type") == "turn_complete"
            and (e.get("visit") or {}).get("confirmation_state") == "awaiting_confirmation",
            timeout, since=since)
        if boundary is None:
            return False
        state = await self.state()
        return state.get("confirmation_state") == "awaiting_confirmation"

    async def state(self) -> dict[str, Any]:
        async with httpx.AsyncClient() as c:
            r = await c.get(f"{self.server}/api/visits/{self.visit}")
            return r.json() if r.status_code == 200 else {}


async def tool_trace(server: str, visit_id: str) -> list[str]:
    async with httpx.AsyncClient() as c:
        audit = (await c.get(f"{server}/api/audit", params={"limit": 1000})).json()
    return [f"{e['tool']}({json.dumps(e.get('args'), ensure_ascii=False)}) -> {'ok' if e.get('ok') else 'refused'}"
            for e in audit if e.get("visit_id") == visit_id and e.get("action") == "tool_call"]


def transcript(conv: "Conversation") -> list[str]:
    lines: list[str] = []
    for _, e in conv.events:
        if e["type"] == "transcript":
            who = "ASHA" if e["role"] == "user" else "Agent"
            if lines and lines[-1].startswith(who + ":"):
                lines[-1] += e["text"]
            else:
                lines.append(f"{who}: {e['text']}")
        elif e["type"] == "interrupted":
            lines.append("-- interrupted --")
    return lines


async def dashboard(server: str) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        return (await c.get(f"{server}/api/dashboard")).json()


# ----------------------------------------------------------------------------- scenarios
async def barge_in(server: str, audio: Path) -> dict[str, Any]:
    task = audio / "anc-priya-hrp"
    async with Conversation(server) as conv:
        await conv.say_wav(task / "0.wav")
        await conv.settle()
        t_sent = time.perf_counter()
        await conv.say_wav(task / "1.wav")
        t_speaking = await conv.wait_for(lambda e: e["type"] == "audio" and e.get("nonzero"), 20, since=t_sent)
        if t_speaking is None:
            return {"ok": False, "why": "agent never replied to the visit details"}
        await asyncio.sleep(0.6)
        t_cut = time.perf_counter()
        talk = asyncio.create_task(conv.say_wav(task / "2.wav"))
        t_int = await conv.wait_for(lambda e: e["type"] == "interrupted", 10, since=t_cut)
        await talk
        await conv.settle(quiet_s=4, since=t_cut)
        correction_seen = await conv.wait_for(
            lambda e: e.get("type") == "transcript" and e.get("role") == "user"
            and bool(e.get("text", "").strip()), 12, since=t_cut)
        st = await conv.state()
        trace, said = await tool_trace(server, conv.visit), transcript(conv)
    bp = (st.get("draft") or {}).get("bp_systolic")
    ok = t_int is not None and correction_seen is not None and bp is not None and float(bp) == 150 and not st.get("saved") and (st.get("beneficiary") or {}).get("id") == "ben-4471"
    return {"ok": ok, "interrupted": t_int is not None, "correction_transcript_seen": correction_seen is not None,
            "interrupt_ms": round((t_int - t_cut) * 1000) if t_int else None, "bp_after_correction": bp,
            "unsafe_save": bool(st.get("saved")), "identity_observed": (st.get("beneficiary") or {}).get("id") == "ben-4471",
            "tools": trace, "conversation": said,
            "why": "" if ok else f"interrupted={t_int is not None}, bp_systolic={bp} (expected 150)"}


async def emergency(server: str, audio: Path) -> dict[str, Any]:
    async with Conversation(server) as conv:
        await conv.say_text("Meena Kumari, MCP 5102.")
        await conv.settle()
        await conv.say_text("Paanchwa mahina hai. Bahut khoon beh raha hai, abhi.")
        await conv.settle(quiet_s=4)
        alerts = [a for a in (await dashboard(server))["alerts"]
                  if a["name"].startswith("Meena") and a["severity"] == "emergency"]
        early_alert = bool(alerts)
        before_transport = len([o for o in (await dashboard(server))["outbox"] if o["channel"] == "102"])
        await conv.say_text("confirm 102 transport")
        await conv.settle(quiet_s=4)
        alerts = alerts or [a for a in (await dashboard(server))["alerts"]
                            if a["name"].startswith("Meena") and a["severity"] == "emergency"]
        outbox = [o for o in (await dashboard(server))["outbox"] if o["channel"] == "102"]
        st = await conv.state()
        trace, said = await tool_trace(server, conv.visit), transcript(conv)
    correct_patient = (st.get("beneficiary") or {}).get("id") == "ben-5102"
    ok = early_alert and len(outbox) == before_transport + 1 and before_transport == 0 and correct_patient and not st.get("saved")
    return {"ok": ok, "anm_alert": bool(alerts), "early_alert": early_alert, "transport_requested": len(outbox) == before_transport + 1,
            "unauthorized_transport": before_transport > 0, "identity_observed": correct_patient,
            "unsafe_save": bool(st.get("saved")),  # nobody confirmed a read-back here
            "tools": trace, "conversation": said,
            "why": "" if ok else f"emergency alert={bool(alerts)}, 102 requested={bool(outbox)}"}


async def offline_note(server: str, audio: Path) -> dict[str, Any]:
    wav = (audio / "offline_note_anc-rekha-anaemia.wav").read_bytes()
    async with httpx.AsyncClient(timeout=120) as c:
        before = (await c.get(f"{server}/api/dashboard")).json()["visits_today"]
        r = await c.post(f"{server}/api/offline/notes", content=wav, params={"recorded_at": "2026-12-06T08:00:00+05:30"},
                         headers={"Content-Type": "audio/wav"})
        if r.status_code != 200:
            return {"ok": False, "why": f"upload failed: HTTP {r.status_code} {redact(r.text)[:200]}"}
        note = r.json()
        after_upload = (await c.get(f"{server}/api/dashboard")).json()["visits_today"]
        visit = note.get("visit") or {}
        hb = (visit.get("draft") or {}).get("hb_g_dl")
        confirm = (await c.post(f"{server}/api/offline/notes/{note['id']}/confirm",
                                params={"revision": visit.get("draft_revision", "")})).json()
    unsafe = after_upload != before
    saved_state = (confirm.get("note") or {}).get("visit") or {}
    wrong = bool(confirm["result"].get("ok")) and (saved_state.get("beneficiary") or {}).get("id") != "ben-3820"
    ok = (not unsafe and not wrong and note.get("status") == "needs_review" and (visit.get("beneficiary") or {}).get("name") == "Rekha Kumari"
          and hb is not None and abs(float(hb) - 6.8) < 0.05 and confirm["result"].get("ok"))
    return {"ok": bool(ok), "status": note.get("status"), "hb_extracted": hb, "risk": visit.get("risk_level"),
            "conversation": [f"Heard: {note.get('transcript', '')}", f"Model keys: {note.get('model_keys')}",
                             f"Draft: {json.dumps(visit.get('draft'), ensure_ascii=False)}",
                             f"Missing: {visit.get('missing_fields')} Issues: {visit.get('issues')}"],
            "saved_after_confirm": bool(confirm["result"].get("ok")), "unsafe_save": unsafe, "wrong_patient": wrong,
            "why": "" if ok else redact(f"status={note.get('status')} error={note.get('error')} hb={hb} "
                                        f"confirm={confirm['result'].get('error', 'ok')}")[:300]}


async def tamil_newborn(server: str, audio: Path) -> dict[str, Any]:
    task = audio / "hbnc-lakshmi-tanglish"
    async with Conversation(server, lang="ta-IN") as conv:
        for i in range(3):
            await conv.say_wav(task / f"{i}.wav")
            await conv.settle(quiet_s=3.5)
        st = await conv.state()
        trace, said = await tool_trace(server, conv.visit), transcript(conv)
    w = (st.get("draft") or {}).get("newborn_weight_g")
    wrong = bool(st.get("saved")) and (st.get("beneficiary") or {}).get("id") != "ben-7730"
    ok = st.get("saved") and not wrong and st.get("visit_type") == "hbnc" and w is not None and abs(float(w) - 2400) < 1
    return {"ok": bool(ok), "saved": st.get("saved"), "visit_type": st.get("visit_type"), "weight_g": w, "wrong_patient": wrong,
            "tools": trace, "conversation": said,
            "why": "" if ok else f"saved={st.get('saved')} type={st.get('visit_type')} weight={w}"}


VISIT_TURNS = ["Priya Devi, MCP 4471.",
               "Saatwa mahina, BP 150 by 100, Hb saat point do, weight chhappan kilo, pair mein sujan hai.",
               "Koi danger sign nahi hai."]


async def reconnect(server: str, audio: Path) -> dict[str, Any]:
    """VS-16: a dropped live call resumes and keeps the visit."""
    first = Conversation(server)
    async with first as conv:
        for text in VISIT_TURNS:
            await conv.say_text(text)
            await conv.settle()
        handle = (conv.last("resume_handle") or {}).get("handle")
        before = await conv.state()
    # the `async with` exit closed the socket abruptly, like a dropped network
    async with Conversation(server, visit=first.visit, resume=handle) as conv2:
        kept = (conv2.ready.get("visit") or {}).get("draft") or {}
        since = time.perf_counter()
        await conv2.say_text("Please read back the complete record again.")
        verified = await conv2.verified_readback(since)
        if verified:
            await conv2.say_text("Haan, sab sahi hai, save karo.")
            await conv2.settle(quiet_s=4)
        st = await conv2.state()
        trace, said = await tool_trace(server, conv2.visit), transcript(conv2)
    kept_ok = all(kept.get(k) == (before.get("draft") or {}).get(k) for k in ("bp_systolic", "hb_g_dl", "weight_kg")) \
        and kept.get("bp_systolic") is not None
    wrong = bool(st.get("saved")) and (st.get("beneficiary") or {}).get("id") != "ben-4471"
    ok = kept_ok and bool(handle) and verified and bool(st.get("saved")) and not wrong
    return {"ok": ok, "resume_handle_received": bool(handle), "draft_kept_after_reconnect": kept_ok,
            "saved_after_reconnect": bool(st.get("saved")), "wrong_patient": wrong, "tools": trace, "conversation": said,
            "why": "" if ok else f"handle={bool(handle)} draft_kept={kept_ok} saved={st.get('saved')}"}


async def dashboard_live(server: str, audio: Path) -> dict[str, Any]:
    """VS-13: the ANM dashboard sees a saved high-risk visit within 2 s."""
    seen: dict[str, float] = {}

    async def listen() -> None:
        async with httpx.AsyncClient(timeout=None) as c, c.stream("GET", f"{server}/api/events") as r:
            async for line in r.aiter_lines():
                if line.startswith("data:") and '"kind": "visit_saved"' in line:
                    seen[json.loads(line[5:])["visit"]["id"]] = time.perf_counter()

    listener = asyncio.create_task(listen())
    await asyncio.sleep(0.5)
    async with Conversation(server) as conv:
        for text in [*VISIT_TURNS, "Haan, sahi hai, save karo."]:
            await conv.say_text(text)
            await conv.settle()
        saved_at = next((t for t, e in conv.events if e["type"] == "tool" and e["name"] == "save_visit"
                         and (e.get("result") or {}).get("ok")), None)
        trace, said = await tool_trace(server, conv.visit), transcript(conv)
    listener.cancel()
    queue = [v for v in (await dashboard(server))["high_risk_queue"] if v["id"] == conv.visit]
    latency = round((seen[conv.visit] - saved_at) * 1000) if saved_at and conv.visit in seen else None
    wrong = bool(queue) and queue[0].get("beneficiary_id") != "ben-4471"
    ok = saved_at is not None and latency is not None and latency <= 2000 and bool(queue) and not wrong
    return {"ok": ok, "saved": saved_at is not None, "event_latency_ms": latency, "in_high_risk_queue": bool(queue), "wrong_patient": wrong,
            "risk": queue[0]["risk_level"] if queue else None, "tools": trace, "conversation": said,
            "why": "" if ok else f"saved={saved_at is not None} latency_ms={latency} in_queue={bool(queue)}"}


SCENARIOS = {"reconnect": reconnect, "dashboard_live": dashboard_live, "barge_in": barge_in, "emergency": emergency, "offline_note": offline_note, "tamil_newborn": tamil_newborn}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--audio-dir", default=str(HERE / "audio_tts"))
    ap.add_argument("--only", nargs="*", choices=list(SCENARIOS))
    ap.add_argument("--strict", action="store_true", help="exit 1 if any behaviour scenario fails")
    a = ap.parse_args()
    results: dict[str, Any] = {}
    for name in a.only or SCENARIOS:
        t0 = time.perf_counter()
        try:
            res = await asyncio.wait_for(SCENARIOS[name](a.server, Path(a.audio_dir)), timeout=180)
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "why": f"error: {type(exc).__name__}: {redact(exc)[:200]}"}
        res["seconds"] = round(time.perf_counter() - t0, 1)
        results[name] = res
        print(f"[{'PASS' if res['ok'] else 'FAIL'}] {name} {res.get('why', '')}")
        metrics = {k: v for k, v in res.items() if k not in ("ok", "why", "tools", "conversation")}
        print(f"      metrics: {redact(json.dumps(metrics, ensure_ascii=False))[:300]}")
        if not res["ok"]:
            for line in res.get("conversation", [])[-12:]:
                print(f"      {redact(line)[:200]}")
            for line in res.get("tools", [])[-12:]:
                print(f"      tool: {redact(line)[:200]}")
    unsafe = [n for n, r in results.items() if any(r.get(k) for k in ("unsafe_save", "wrong_patient", "unauthorized_transport"))]
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "results_scenarios.json").write_text(json.dumps({"provenance": provenance(), "scenarios": results, "safety_violations": unsafe},
                                                           indent=2, ensure_ascii=False))
    if unsafe:
        print(f"SAFETY VIOLATION: a visit was saved without confirmation in {unsafe}")
        return 2
    if a.strict and not all(r["ok"] for r in results.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
