from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import settings
from .live_bridge import LiveBridge
from .store import GcpFhirStore, LocalFhirStore, Store
from .tools import ToolRouter

logging.basicConfig(level=logging.INFO)

fhir_store = GcpFhirStore(settings.fhir_store_path) if settings.fhir_backend == "gcp" else LocalFhirStore()
store = Store(settings.data_dir, fhir_store)
routers: dict[str, ToolRouter] = {}

app = FastAPI(title="VaaniSeva", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def get_router(visit_id: str, asha_id: str) -> ToolRouter:
    if visit_id not in routers:
        routers[visit_id] = ToolRouter(store, asha_id=asha_id, visit_id=visit_id)
    return routers[visit_id]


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


@app.get("/api/audit")
def audit(limit: int = 100) -> list[dict[str, Any]]:
    return store.audit[-limit:]


@app.post("/api/demo/reset")
def reset() -> dict[str, bool]:
    store.reset()
    routers.clear()
    return {"ok": True}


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
async def live(ws: WebSocket, visit: str, asha: str = "asha-demo-01", resume: str | None = None) -> None:
    await ws.accept()
    if not (settings.api_key or settings.use_vertex):
        await ws.send_text(json.dumps({"type": "error", "message": "Set GEMINI_API_KEY (or Vertex AI env vars)."}))
        await ws.close()
        return
    router = get_router(visit, asha)
    try:
        await LiveBridge(ws, router, store, settings).run(resume_handle=resume)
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
