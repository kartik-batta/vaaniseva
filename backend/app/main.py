from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from dataclasses import replace

from .config import LIVE_LANGUAGES, settings
from .live_bridge import LiveBridge
from .offline import OfflineNotes
from .store import GcpFhirStore, LocalFhirStore, Store
from .tools import ToolRouter

logging.basicConfig(level=logging.INFO)

fhir_store = GcpFhirStore(settings.fhir_store_path) if settings.fhir_backend == "gcp" else LocalFhirStore()
store = Store(settings.data_dir, fhir_store)
routers: dict[str, ToolRouter] = {}

app = FastAPI(title="VaaniSeva", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

OPEN_PATHS = {"/api/health"}


def access_ok(code: str | None) -> bool:
    """True when no access code is configured, or the given code matches it (constant-time)."""
    return not settings.access_code or hmac.compare_digest((code or "").encode(), settings.access_code.encode())


@app.middleware("http")
async def access_gate(request, call_next):
    """With APP_ACCESS_CODE set, every API call needs it (header X-Access-Code, or ?code= for EventSource)."""
    path = request.url.path
    if path.startswith("/api/") and path not in OPEN_PATHS:
        if not access_ok(request.headers.get("x-access-code") or request.query_params.get("code")):
            return JSONResponse({"detail": "access code required"}, status_code=401)
    return await call_next(request)


def get_router(visit_id: str, asha_id: str) -> ToolRouter:
    if visit_id not in routers:
        routers[visit_id] = ToolRouter(store, asha_id=asha_id, visit_id=visit_id)
    return routers[visit_id]


offline_notes = OfflineNotes(store, settings, get_router)


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "model": settings.model, "gemini_configured": bool(settings.api_key or settings.use_vertex)}


@app.get("/api/beneficiaries")
def beneficiaries() -> list[dict[str, Any]]:
    return [{k: b.get(k) for k in ("id", "name", "mcp_card", "village", "type", "language")}
            for b in store.beneficiaries.values()]


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    return store.dashboard()


@app.get("/api/visits/{visit_id}")
def visit_state(visit_id: str) -> dict[str, Any]:
    if visit_id not in routers:
        raise HTTPException(404, "unknown visit")
    return routers[visit_id].state()


@app.get("/api/fhir/{rtype}")
def fhir_search(rtype: str, patient: str | None = None) -> list[dict[str, Any]]:
    return store.fhir.search(rtype, patient)


@app.get("/api/incentives")
def incentives(visit: str | None = None) -> list[dict[str, Any]]:
    return [i for i in store.incentives if visit is None or i["visit_id"] == visit]


@app.get("/api/metrics")
def metrics(limit: int = 200) -> list[dict[str, Any]]:
    """Per-turn latency metrics reported by browsers (also appended to metrics.jsonl)."""
    return list(store.turn_metrics)[-limit:]


@app.get("/api/audit")
def audit(limit: int = 100) -> list[dict[str, Any]]:
    return store.audit[-limit:]


@app.post("/api/demo/reset")
def reset() -> dict[str, bool]:
    store.reset()
    routers.clear()
    offline_notes.notes.clear()
    return {"ok": True}


@app.post("/api/alerts/{alert_id}/ack")
def ack_alert(alert_id: str, by: str = "anm-demo-01") -> dict[str, Any]:
    alert = store.ack_alert(alert_id, by)
    if not alert:
        raise HTTPException(404, "unknown alert")
    return alert


# ------------------------------------------------------------ benchmark recorder (VS-17)
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_WAV_BYTES = 5 * 1024 * 1024


def _eval_tasks() -> list[dict[str, Any]]:
    path = settings.eval_dir / "tasks" / "sample_tasks.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _speaker_dir(speaker: str) -> Any:
    if not SAFE_ID.match(speaker.lower()):
        raise HTTPException(400, "speaker must be letters, digits and dashes")
    return settings.eval_dir / "audio_human" / speaker.lower()


@app.get("/api/eval/tasks")
def eval_tasks(speaker: str = "spk-01") -> list[dict[str, Any]]:
    root = _speaker_dir(speaker)
    out = []
    for t in _eval_tasks():
        recorded = [(root / t["id"] / f"{i}.wav").is_file() for i in range(len(t["turns"]))]
        out.append({"id": t["id"], "language": t.get("language"), "turns": t["turns"], "recorded": recorded})
    return out


@app.post("/api/eval/audio/{task_id}/{turn}")
async def eval_upload(task_id: str, turn: int, request: Request, speaker: str = "anon",
                      consent: bool = False) -> dict[str, Any]:
    task = next((t for t in _eval_tasks() if t["id"] == task_id), None)
    if not SAFE_ID.match(task_id) or task is None:
        raise HTTPException(404, "unknown task")
    if not 0 <= turn < len(task["turns"]):
        raise HTTPException(400, "turn out of range")
    if not consent:
        raise HTTPException(400, "the speaker's consent is required")
    folder = _speaker_dir(speaker) / task_id
    body = await request.body()
    if len(body) > MAX_WAV_BYTES or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise HTTPException(400, "expected a WAV file under 5 MB")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{turn}.wav").write_bytes(body)
    (folder / f"{turn}.json").write_text(json.dumps({"speaker": speaker.lower(), "source": "human", "consent": True,
                                                     "text": task["turns"][turn]}, ensure_ascii=False))
    return {"ok": True, "path": f"eval/audio_human/{speaker.lower()}/{task_id}/{turn}.wav", "bytes": len(body)}


@app.get("/api/eval/recordings.zip")
def eval_download(speaker: str) -> StreamingResponse:
    """One speaker's recordings as a zip whose top folder is the speaker ID, ready to upload to
    eval/audio_human/ in the repo."""
    import io
    import zipfile

    root = _speaker_dir(speaker)
    files = sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []
    if not files:
        raise HTTPException(404, "no recordings for this speaker yet")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            z.write(p, f"{root.name}/{p.relative_to(root)}")
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{root.name}.zip"'})


# ------------------------------------------------------------ offline voice notes (VS-16)
@app.post("/api/offline/notes")
async def offline_upload(request: Request, asha: str = "asha-demo-01", recorded_at: str | None = None) -> dict[str, Any]:
    if not (settings.api_key or settings.use_vertex):
        raise HTTPException(503, "Set GEMINI_API_KEY to process voice notes")
    body = await request.body()
    if len(body) > MAX_WAV_BYTES * 4 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise HTTPException(400, "expected a WAV file under 20 MB")
    return await offline_notes.ingest(body, asha, recorded_at)


@app.get("/api/offline/notes")
def offline_list() -> list[dict[str, Any]]:
    return offline_notes.list()


@app.post("/api/offline/notes/{note_id}/confirm")
async def offline_confirm(note_id: str, revision: str, by: str = "asha-demo-01") -> dict[str, Any]:
    if note_id not in offline_notes.notes:
        raise HTTPException(404, "unknown note")
    return await offline_notes.confirm(note_id, by, revision)


@app.post("/api/visits/{visit_id}/tools/{name}")
async def follow_up(visit_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Follow-up actions from the review screen. Saving is never possible here."""
    if visit_id not in routers:
        raise HTTPException(404, "unknown visit")
    if name not in ToolRouter.FOLLOW_UP_TOOLS:
        raise HTTPException(400, f"{name} is not a follow-up action")
    router = routers[visit_id]
    if name == "request_transport":
        result = await router.request_transport_by_tap(args.get("revision", ""))
    else:
        result = await router.call(name, args)
    return {"result": result, "visit": router.state()}


class SimCall(BaseModel):
    visit_id: str
    name: str
    args: dict[str, Any] = {}
    user_text: str | None = None
    asha_id: str = "asha-demo-01"


@app.post("/api/sim/tool")
async def sim_tool(call: SimCall) -> dict[str, Any]:
    """Run a tool without Gemini: for tests, the eval harness and a no-network demo fallback."""
    router = get_router(call.visit_id, call.asha_id)
    if call.user_text:
        router.on_user_text(call.user_text)
    result = await router.call(call.name, call.args)
    return {"result": result, "visit": router.state()}


@app.get("/api/events")
async def events() -> StreamingResponse:
    async def stream():
        q = store.subscribe()
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            store.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.websocket("/ws/live")
async def live(ws: WebSocket, visit: str, asha: str = "asha-demo-01", resume: str | None = None,
               lang: str | None = None, code: str | None = None) -> None:
    await ws.accept()
    if not access_ok(code):
        await ws.send_text(json.dumps({"type": "error", "message": "access code required"}))
        await ws.close(code=4401)
        return
    if not (settings.api_key or settings.use_vertex):
        await ws.send_text(json.dumps({"type": "error", "message": "Set GEMINI_API_KEY (or Vertex AI env vars)."}))
        await ws.close()
        return
    router = get_router(visit, asha)
    try:
        s = replace(settings, language_code=lang) if lang in LIVE_LANGUAGES else settings
        await LiveBridge(ws, router, store, s).run(resume_handle=resume)
    except WebSocketDisconnect:
        pass


# Serve the built frontend (single container deploy).
if settings.frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str) -> FileResponse:
        target = settings.frontend_dist / path
        if path and target.is_file():
            return FileResponse(target)
        return FileResponse(settings.frontend_dist / "index.html")
