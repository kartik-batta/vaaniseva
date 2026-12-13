from __future__ import annotations

import asyncio
import os
import shutil
import time
import uuid
import hashlib
import io
import wave
from datetime import datetime, timedelta, timezone
from contextvars import ContextVar
from urllib.parse import urlsplit
import json
import logging
import re
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool

from dataclasses import replace

from .config import LIVE_LANGUAGES, settings
from .genai_client import vertex_configuration
from .observability import snapshot_metrics
from .live_bridge import LiveBridge
from .offline import OfflineNotes
from .store import LocalFhirStore, Store
from .cloud_fhir import HealthcareClient, PublicationError, publish_visit, receipt
from .tools import ToolRouter
from . import actions
from . import sessions
from .persistence import FirestoreRepository, PersistenceError, Conflict, CapacityExceeded, decode

logging.basicConfig(level=logging.INFO)

fhir_store = LocalFhirStore()
if settings.use_vertex:
    vertex_configuration()  # validate route, not model availability or regional residency
store = Store(settings.data_dir, fhir_store)
routers: dict[str, ToolRouter] = {}

app = FastAPI(title="VaaniSeva", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
repository = None
if settings.state_backend not in {'memory', 'firestore'}:
    raise RuntimeError('Unknown STATE_BACKEND')
if settings.fhir_backend not in {'local', 'gcp'}:
    raise RuntimeError('Unknown FHIR_BACKEND')
if settings.fhir_backend == 'gcp' and (settings.state_backend != 'firestore' or not settings.admin_access_code):
    raise RuntimeError('Cloud publication requires durable state and admin code')
cloud_fhir = HealthcareClient(settings.fhir_store_path) if settings.fhir_backend == 'gcp' else None
if settings.test_sms_enabled and (settings.state_backend != "firestore" or not settings.admin_access_code):
    raise RuntimeError("Test SMS requires authenticated durable workspace and admin code")
test_gateway = (actions.TwilioGateway(settings.test_sms_account, settings.test_sms_token, settings.test_sms_sender,
                                    settings.test_sms_recipient) if settings.test_sms_enabled else None)
if settings.state_backend == 'firestore':
    if not settings.access_code:
        raise RuntimeError('Durable demo requires scoped access codes')
    repository = FirestoreRepository(settings.firestore_project, settings.firestore_database, settings.firestore_collection)


class Workspace:
    def __init__(self, scoped, workspace_id=None, record=None, durable=None):
        self.id = (workspace_id or uuid.uuid4().hex) if scoped else "local"
        self.auth = {}
        self.scoped = scoped
        self.root = settings.data_dir / "sessions" / self.id if scoped else settings.data_dir
        self.store = Store(self.root) if scoped else store
        self.routers = {} if scoped else routers
        self.active_visits = set()
        self.publication_lock = asyncio.Lock()
        self.resume_handles = {}
        self.offline = OfflineNotes(self.store, replace(settings, data_dir=self.root), self.router) if scoped else offline_notes
        if durable is not None:
            if not scoped:
                raise PersistenceError("Durability requires authenticated workspace")
            self.store.bind(durable, self.id, self.snapshot, self.restore)
            if record is not None:
                try:
                    self.restore(decode(record.payload))
                except (KeyError, TypeError, ValueError, HTTPException) as exc:
                    raise PersistenceError("Invalid stored workspace schema") from exc
                self.store.version = record.version
                for note in self.offline.notes.values():
                    if note["status"] == "processing":
                        note.update(status="failed", error="Extraction interrupted; record a new note.")

    def snapshot(self):
        return {"auth": self.auth, "store": self.store.snapshot(),
                "routers": {k: r.durable_state() for k, r in self.routers.items()}, "notes": self.offline.notes}

    def restore(self, data):
        self.auth = data["auth"]
        self.store.restore(data["store"])
        self.offline.notes = data["notes"]
        for visit_id in set(self.routers) - set(data["routers"]):
            del self.routers[visit_id]
        for visit_id, state in data["routers"].items():
            self.router(visit_id, state["asha_id"]).restore_durable(state)
        self.resume_handles.clear()

    def router(self, visit_id, asha_id="asha-demo-01"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", visit_id):
            raise HTTPException(400, "invalid visit identifier")
        if visit_id not in self.routers:
            if self.scoped and len(self.routers) >= sessions.MAX_VISITS:
                raise HTTPException(429, "workspace visit limit")
            self.routers[visit_id] = ToolRouter(self.store, asha_id=f"asha-{self.id}" if self.scoped else asha_id,
                                               visit_id=visit_id)
        return self.routers[visit_id]

    def cleanup(self):
        if self.scoped:
            shutil.rmtree(self.root, ignore_errors=True)


def get_router(visit_id, asha_id):
    return local_workspace.router(visit_id, asha_id)


offline_notes = OfflineNotes(store, settings, get_router)
local_workspace = Workspace(False)
current = ContextVar("workspace", default=local_workspace)
registry = (sessions.DurableSessions(repository, lambda wid, row: Workspace(True, wid, row, repository))
            if repository is not None else sessions.Sessions())


def ws_local(scope):
    return (repository is None and settings.local_dev and not os.getenv("K_SERVICE") and not settings.access_code
            and scope.client is not None and scope.client.host in {"127.0.0.1", "::1", "testclient"})


def origin_ok(scope):
    if scope.headers.get("sec-fetch-site") == "cross-site":
        return False
    origin = scope.headers.get("origin")
    if not origin:
        return True
    parsed = urlsplit(origin)
    return parsed.netloc == scope.headers.get("host") and parsed.scheme in {"https", "http"}


def error(message, code):
    return JSONResponse({"detail": message}, status_code=code, headers={"Cache-Control": "no-store"})


@app.exception_handler(PersistenceError)
async def persistence_error(request, exc):
    return error(str(exc), 409 if isinstance(exc, Conflict) else 507 if isinstance(exc, CapacityExceeded) else 503)


@app.middleware("http")
async def access_gate(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/") or path == "/api/health":
        return await call_next(request)
    if not origin_ok(request):
        return error("cross-origin request denied", 403)
    if path == "/api/login":
        return await call_next(request)
    if ws_local(request):
        request.state.role = "admin"
        return await call_next(request)
    registry.prune()
    try:
        session = registry.get(request.cookies.get(sessions.COOKIE))
    except PersistenceError as exc:
        return await persistence_error(request, exc)
    if not session:
        return error("session required", 401)
    claimed = request.headers.get("x-workspace") or request.query_params.get("workspace")
    if claimed and claimed != session.workspace.id:
        return error("workspace changed; reload before continuing", 409)
    if session.exclusive or (session.workspace.publication_lock.locked() and request.method != "GET"):
        return error("workspace operation in progress", 409)
    if session.role not in sessions.roles_for(path, request.method):
        return error("role not authorized", 403)
    if not session.allow_request():
        return error("request limit reached", 429)
    exclusive = path in {"/api/demo/reset", "/api/logout"}
    if exclusive and session.active:
        return error("stop active operations first", 409)
    session.exclusive = exclusive
    request.state.session = session
    request.state.role = session.role
    token = current.set(session.workspace)
    session.active += 1
    try:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        session.active -= 1
        if exclusive:
            session.exclusive = False
        current.reset(token)


class Login(BaseModel):
    code: str


@app.post("/api/login")
async def login(body: Login, request: Request):
    if not registry.login_allowed():
        return error("too many login attempts", 429)
    if not settings.access_code:
        return error("secure synthetic demo not configured", 503)
    role = sessions.role_for(body.code, settings)
    if not role:
        return error("invalid access code", 401)
    registry.prune()
    old_token = request.cookies.get(sessions.COOKIE)
    old = registry.get(old_token)
    if old:
        if old.active or old.exclusive:
            return error("stop active operations before switching role", 409)
        token, session = registry.rotate(old_token, old, role)
    else:
        if len(registry.entries) >= sessions.MAX_SESSIONS:
            return error("demo capacity reached", 503)
        token, session = registry.issue(Workspace(True, durable=repository), role)
    result = JSONResponse({"role": session.role, "workspace": session.workspace.id})
    result.set_cookie(sessions.COOKIE, token, httponly=True, secure=True, samesite="strict",
                      max_age=max(1, int(session.expires - time.monotonic())), path="/")
    result.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/session")
async def session_info(request: Request):
    return {"role": request.state.role, "workspace": current.get().id}


@app.post("/api/logout")
async def logout(request: Request):
    session = getattr(request.state, "session", None)
    if session:
        registry.revoke(session)
    response = JSONResponse({"ok": True})
    response.delete_cookie(sessions.COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "model": settings.model, "gemini_configured": bool(settings.api_key or settings.use_vertex),
            "state_backend": settings.state_backend, "fhir_backend": settings.fhir_backend,
            "synthetic_demo_only": os.getenv("K_SERVICE") == "vaaniseva-demo",
            "test_sms_enabled": settings.test_sms_enabled,
            "model_backend": "vertex_adc" if settings.use_vertex else "developer_api",
            "inference_location_verified": False,
            "build_sha": os.getenv("APP_BUILD_SHA", "") if re.fullmatch(r"[a-f0-9]{40}", os.getenv("APP_BUILD_SHA", "")) else None}


@app.get("/api/beneficiaries")
async def beneficiaries() -> list[dict[str, Any]]:
    return [{k: b.get(k) for k in ("id", "name", "mcp_card", "village", "type", "language")}
            for b in current.get().store.beneficiaries.values()]


@app.get("/api/dashboard")
async def dashboard() -> dict[str, Any]:
    result = current.get().store.dashboard()
    workspace = current.get()
    result["durable"] = bool(workspace.store.repository)
    result["cloud_fhir_enabled"] = bool(cloud_fhir and workspace.scoped and workspace.store.repository)
    result["test_sms_enabled"] = bool(test_gateway and workspace.scoped and workspace.store.repository)
    result["test_sms_recipient"] = test_gateway.masked_recipient if result["test_sms_enabled"] else None
    result["external_actions"] = [actions.public_view(a) for a in workspace.store.external_actions.values()]
    result["publications"] = [{"visit_id": v["id"], "name": v["name"], **receipt(workspace.store.fhir_publications.get(v["id"]))}
                              for v in workspace.store.visits]
    return result


@app.get("/api/visits/{visit_id}")
async def visit_state(visit_id: str) -> dict[str, Any]:
    if visit_id not in current.get().routers:
        raise HTTPException(404, "unknown visit")
    return current.get().routers[visit_id].state()


@app.get("/api/visits/{visit_id}/publication")
async def publication_status(visit_id: str):
    workspace = current.get()
    if not any(v["id"] == visit_id for v in workspace.store.visits):
        raise HTTPException(404, "unknown committed visit")
    return receipt(workspace.store.fhir_publications.get(visit_id))


@app.post("/api/visits/{visit_id}/publish")
async def publication(visit_id: str, request: Request):
    """Explicit administrator publication; no arbitrary payload, URL or resource ID."""
    if request.state.role != "admin":
        raise HTTPException(403, "administrator required")
    workspace = current.get()
    if not cloud_fhir or not workspace.scoped or not workspace.store.repository:
        raise HTTPException(409, "Cloud FHIR publication not configured")
    if not any(v["id"] == visit_id for v in workspace.store.visits):
        raise HTTPException(404, "unknown committed visit")
    if workspace.active_visits or workspace.publication_lock.locked() or request.state.session.active > 1:
        raise HTTPException(409, "Stop active voice or publication operations first")
    async with workspace.publication_lock:
        return await publish_visit(workspace, visit_id, cloud_fhir, abdm=settings.fhir_validate_abdm)


class TestSMSConsent(BaseModel):
    revision: str
    consent: StrictBool


class FollowupOutcome(BaseModel):
    outcome: str


def action_workspace(request, *, test_sms=False):
    workspace = current.get()
    if test_sms and (not test_gateway or not workspace.scoped or not workspace.store.repository or request.state.role != "admin"):
        raise HTTPException(403, "Approved durable admin test gateway required")
    session = getattr(request.state, "session", None)
    if workspace.active_visits or workspace.publication_lock.locked() or (session and session.active > 1):
        raise HTTPException(409, "Stop active voice or workspace operations first")
    return workspace


@app.post("/api/actions/sms/{sms_id}/propose")
async def propose_test_sms(sms_id: str, request: Request):
    workspace = action_workspace(request, test_sms=True)
    with workspace.store.atomic():
        return actions.public_view(actions.propose(workspace.store, sms_id, test_gateway))


@app.post("/api/actions/{action_id}/authorize")
async def authorize_test_sms(action_id: str, body: TestSMSConsent, request: Request):
    workspace = action_workspace(request, test_sms=True)
    with workspace.store.atomic():
        return actions.public_view(actions.authorize(workspace.store, action_id, body.revision, body.consent,
                                                     test_gateway, "admin-" + workspace.id))


@app.post("/api/actions/{action_id}/process")
async def process_test_sms(action_id: str, request: Request):
    workspace = action_workspace(request, test_sms=True)
    async with workspace.publication_lock:
        return actions.public_view(await actions.process(workspace.store, action_id, test_gateway))


@app.post("/api/actions/followup/{action_id}/outcome")
async def followup_outcome(action_id: str, body: FollowupOutcome, request: Request):
    if request.state.role not in {"anm", "admin"}:
        raise HTTPException(403, "Supervisor role required")
    workspace = action_workspace(request)
    with workspace.store.atomic():
        return actions.record_followup(workspace.store, action_id, body.outcome, request.state.role + "-" + workspace.id)


@app.get("/api/fhir/{rtype}")
async def fhir_search(rtype: str, patient: str | None = None) -> list[dict[str, Any]]:
    return current.get().store.fhir.search(rtype, patient)


@app.get("/api/incentives")
async def incentives(visit: str | None = None) -> list[dict[str, Any]]:
    return [i for i in current.get().store.incentives if visit is None or i["visit_id"] == visit]


@app.get("/api/metrics")
async def metrics(limit: int = 200) -> list[dict[str, Any]]:
    """Per-turn latency metrics reported by browsers (also appended to metrics.jsonl)."""
    return list(current.get().store.turn_metrics)[-max(1, min(limit, 1000)):]


@app.get("/api/observability/export")
async def observability_export(request: Request):
    """Read-only coarse snapshot of the current admin workspace; never export records."""
    if getattr(request.state, "role", None) != "admin" or not current.get().scoped:
        raise HTTPException(403, "Scoped admin workspace required")
    workspace = current.get()
    return snapshot_metrics(workspace.store.turn_metrics, workspace.store.visits)


@app.get("/api/audit")
async def audit(limit: int = 100) -> list[dict[str, Any]]:
    return current.get().store.audit[-max(1, min(limit, 1000)):]


@app.post("/api/demo/reset")
async def reset() -> dict[str, bool]:
    if current.get().store.repository:
        raise HTTPException(409, "Durable workspace records are retained; sign out and create a new workspace")
    current.get().store.reset()
    current.get().routers.clear()
    current.get().resume_handles.clear()
    current.get().offline.notes.clear()
    return {"ok": True}


@app.post("/api/alerts/{alert_id}/ack")
async def ack_alert(alert_id: str, by: str = "anm-demo-01") -> dict[str, Any]:
    with current.get().store.atomic():
        alert = current.get().store.ack_alert(alert_id, f"anm-{current.get().id}" if current.get().scoped else by)
    if not alert:
        raise HTTPException(404, "unknown alert")
    return alert


# ------------------------------------------------------------ benchmark recorder (VS-17)
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_WAV_BYTES = 5 * 1024 * 1024


async def bounded_body(request: Request, limit: int) -> bytes:
    buf = bytearray()
    async for chunk in request.stream():
        if len(buf) + len(chunk) > limit:
            raise HTTPException(413, "request too large")
        buf.extend(chunk)
    return bytes(buf)


def _eval_tasks() -> list[dict[str, Any]]:
    path = settings.eval_dir / "tasks" / "benchmark_tasks.json"
    if not path.is_file():
        path = settings.eval_dir / "tasks" / "sample_tasks.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _speaker_dir(speaker: str) -> Any:
    if not SAFE_ID.match(speaker.lower()):
        raise HTTPException(400, "speaker must be letters, digits and dashes")
    root = current.get().root if current.get().scoped else settings.eval_dir
    return root / "audio_human" / speaker.lower()


def _recording_valid(folder, task, i, speaker):
    try:
        audio = folder / f"{i}.wav"
        meta = json.loads(audio.with_suffix(".json").read_text())
        return (meta.get("consent") is True and meta.get("consent_version") == "vs32-consent-1"
                and meta.get("speaker") == speaker.lower() and meta.get("text") == task["turns"][i]
                and meta.get("split") == task.get("split") and meta.get("audio_sha256") == hashlib.sha256(audio.read_bytes()).hexdigest()
                and datetime.fromisoformat(meta["expires_at"]) > datetime.now(timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def _purge_expired(root):
    # Opportunistic cleanup on recorder access; external exports require owner deletion.
    if not root.exists():
        return
    for audio in root.rglob("*.wav"):
        try:
            meta = json.loads(audio.with_suffix(".json").read_text())
            expired = datetime.fromisoformat(meta["expires_at"]) <= datetime.now(timezone.utc)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            expired = True
        if expired:
            audio.unlink(missing_ok=True)
            audio.with_suffix(".json").unlink(missing_ok=True)


@app.get("/api/eval/tasks")
async def eval_tasks(speaker: str = "dev-01") -> list[dict[str, Any]]:
    root = _speaker_dir(speaker)
    _purge_expired(root)
    out = []
    for t in _eval_tasks():
        if t.get("recording_slot") and t["recording_slot"] != speaker.lower():
            continue
        recorded = [_recording_valid(root / t["id"], t, i, speaker) for i in range(len(t["turns"]))]
        out.append({"id": t["id"], "language": t.get("language"), "split": t.get("split"), "turns": t["turns"], "recorded": recorded})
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
    if task.get("recording_slot") and task["recording_slot"] != speaker.lower():
        raise HTTPException(403, "task not assigned to this speaker slot")
    folder = _speaker_dir(speaker) / task_id
    body = await bounded_body(request, MAX_WAV_BYTES)
    if len(body) > MAX_WAV_BYTES or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise HTTPException(400, "expected a WAV file under 5 MB")
    try:
        with wave.open(io.BytesIO(body), "rb") as w:
            if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2) or not 1600 <= w.getnframes() <= 1920000:
                raise ValueError("expected 16 kHz mono PCM16, 0.1–120 seconds")
            if len(w.readframes(w.getnframes())) != w.getnframes() * 2:
                raise ValueError("truncated WAV")
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(400, "invalid PCM16 recording")
    folder.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    (folder / f"{turn}.wav").write_bytes(body)
    (folder / f"{turn}.json").write_text(json.dumps({"speaker": speaker.lower(), "source": "human", "consent": True,
        "consent_version": "vs32-consent-1", "recorded_at": now.isoformat(), "expires_at": (now + timedelta(days=30)).isoformat(),
        "split": task.get("split"), "text": task["turns"][turn], "audio_sha256": hashlib.sha256(body).hexdigest()}, ensure_ascii=False))
    return {"ok": True, "path": f"eval/audio_human/{speaker.lower()}/{task_id}/{turn}.wav", "bytes": len(body)}


@app.delete("/api/eval/recordings")
async def eval_delete(speaker: str):
    root = _speaker_dir(speaker)
    if root.exists():
        try:
            shutil.rmtree(root)
        except OSError:
            raise HTTPException(503, "recording deletion incomplete; retry or contact the evaluation owner")
    return {"ok": True, "scope": "current workspace only"}


@app.get("/api/eval/recordings.zip")
async def eval_download(speaker: str) -> StreamingResponse:
    """Export only currently consented, script-matching clips from this workspace."""
    import zipfile
    root = _speaker_dir(speaker)
    _purge_expired(root)
    files = []
    for task in _eval_tasks():
        if task.get("recording_slot") and task["recording_slot"] != speaker.lower():
            continue
        folder = root / task["id"]
        for i in range(len(task["turns"])):
            if _recording_valid(folder, task, i, speaker):
                files.extend([folder / f"{i}.wav", folder / f"{i}.json"])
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
async def offline_upload(request: Request, asha: str = "asha-demo-01", recorded_at: str | None = None, client_note_id: str | None = None) -> dict[str, Any]:
    if not (settings.api_key or settings.use_vertex):
        raise HTTPException(503, "Set GEMINI_API_KEY to process voice notes")
    body = await bounded_body(request, MAX_WAV_BYTES * 4)
    if len(body) > MAX_WAV_BYTES * 4 or body[:4] != b"RIFF" or body[8:12] != b"WAVE":
        raise HTTPException(400, "expected a WAV file under 20 MB")
    try:
        with wave.open(io.BytesIO(body), "rb") as wav:
            if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2) or not 1600 <= wav.getnframes() <= 4800000:
                raise ValueError("expected 16 kHz mono PCM16, 0.1–300 seconds")
            if len(wav.readframes(wav.getnframes())) != wav.getnframes() * 2:
                raise ValueError("truncated WAV")
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(400, "invalid PCM16 voice note")
    workspace = current.get()
    if client_note_id is not None and not re.fullmatch(r"[a-f0-9-]{36}", client_note_id):
        raise HTTPException(400, "invalid client note ID")
    if workspace.scoped and len(workspace.routers) >= sessions.MAX_VISITS and client_note_id not in workspace.offline.notes:
        raise HTTPException(429, "workspace visit limit")
    return await workspace.offline.ingest(body, f"asha-{workspace.id}" if workspace.scoped else asha, recorded_at, client_note_id)


@app.get("/api/offline/notes")
async def offline_list() -> list[dict[str, Any]]:
    return current.get().offline.list()


class OfflineEdit(BaseModel):
    revision: str
    fields: dict[str, Any]


@app.patch("/api/offline/notes/{note_id}")
async def offline_edit(note_id: str, body: OfflineEdit):
    workspace = current.get()
    if note_id not in workspace.offline.notes:
        raise HTTPException(404, "unknown note")
    if workspace.offline.notes[note_id]["visit_id"] in workspace.active_visits:
        raise HTTPException(409, "visit has an active voice connection")
    return await workspace.offline.edit(note_id, f"asha-{workspace.id}", body.revision, body.fields)


@app.post("/api/offline/notes/{note_id}/confirm")
async def offline_confirm(note_id: str, revision: str, by: str = "asha-demo-01") -> dict[str, Any]:
    if note_id not in current.get().offline.notes:
        raise HTTPException(404, "unknown note")
    if current.get().offline.notes[note_id]["visit_id"] in current.get().active_visits:
        raise HTTPException(409, "visit has an active voice connection")
    return await current.get().offline.confirm(note_id, f"asha-{current.get().id}" if current.get().scoped else by, revision)


@app.post("/api/visits/{visit_id}/tools/{name}")
async def follow_up(visit_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Follow-up actions from the review screen. Saving is never possible here."""
    if visit_id not in current.get().routers:
        raise HTTPException(404, "unknown visit")
    if name not in ToolRouter.FOLLOW_UP_TOOLS:
        raise HTTPException(400, f"{name} is not a follow-up action")
    if visit_id in current.get().active_visits:
        raise HTTPException(409, "visit has an active voice connection")
    router = current.get().routers[visit_id]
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
    if call.visit_id in current.get().active_visits:
        raise HTTPException(409, "visit has an active voice connection")
    router = current.get().router(call.visit_id, call.asha_id)
    if call.user_text:
        router.on_user_text(call.user_text)
    result = await router.call(call.name, call.args)
    return {"result": result, "visit": router.state()}


@app.get("/api/events")
async def events(request: Request) -> StreamingResponse:
    workspace = current.get()
    session = getattr(request.state, "session", None)
    async def stream():
        q = workspace.store.subscribe()
        try:
            yield "retry: 2000\n\n"
            while not session or session.valid():
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15)
                    if session and not session.valid():
                        break
                    yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            workspace.store.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.websocket("/ws/live")
async def live(ws: WebSocket, visit: str, asha: str = "asha-demo-01", resume: str | None = None,
               lang: str | None = None, workspace: str | None = None) -> None:
    await ws.accept()
    local = ws_local(ws)
    registry.prune()
    try:
        session = registry.get(ws.cookies.get(sessions.COOKIE))
    except PersistenceError:
        await ws.close(code=1013)
        return
    if not origin_ok(ws) or (not local and (not session or session.role not in {"asha", "admin"})):
        await ws.send_text(json.dumps({"type": "error", "message": "session required or role not authorized"}))
        await ws.close(code=4401)
        return
    if session and (session.exclusive or (workspace and workspace != session.workspace.id)):
        await ws.close(code=4403)
        return
    workspace = local_workspace if local else session.workspace
    if not (settings.api_key or settings.use_vertex):
        await ws.send_text(json.dumps({"type": "error", "message": "Set GEMINI_API_KEY (or Vertex AI env vars)."}))
        await ws.close()
        return
    if workspace.publication_lock.locked() or visit in workspace.active_visits or (session and (workspace.active_visits or registry.live >= sessions.MAX_LIVE)):
        await ws.close(code=4429)
        return
    try:
        router = workspace.router(visit, asha)
    except HTTPException:
        await ws.close(code=4400)
        return
    if resume and workspace.resume_handles.get(visit) != resume:
        await ws.close(code=4403)
        return
    if not local:
        resume = workspace.resume_handles.get(visit)
    workspace.active_visits.add(visit)
    if session:
        session.active += 1
        registry.live += 1
    try:
        s = replace(settings, language_code=lang) if lang in LIVE_LANGUAGES else settings
        bridge = LiveBridge(ws, router, workspace.store, s)
        bridge.expose_resume = local
        if not local:
            bridge.diagnostics = None
        duration = min(900, max(0.01, session.expires - time.monotonic())) if session else 900
        try:
            await asyncio.wait_for(bridge.run(resume_handle=resume), timeout=duration)
        finally:
            if bridge.resume_handle:
                workspace.resume_handles[visit] = bridge.resume_handle
    except PersistenceError:
        workspace.resume_handles.pop(visit, None)
        await ws.send_text(json.dumps({"type": "error", "message": "Workspace storage unavailable; reconnect and check the saved record."}))
        await ws.close(code=1013)
    except asyncio.TimeoutError:
        await ws.close(code=4408)
    except WebSocketDisconnect:
        pass
    finally:
        workspace.active_visits.discard(visit)
        if session:
            registry.live -= 1
            session.active -= 1


# Serve the built frontend (single container deploy).
if settings.frontend_dist.exists():
    app.mount("/assets", StaticFiles(directory=settings.frontend_dist / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str) -> FileResponse:
        target = (settings.frontend_dist / path).resolve()
        if path and target.is_relative_to(settings.frontend_dist.resolve()) and target.is_file():
            return FileResponse(target)
        return FileResponse(settings.frontend_dist / "index.html")
