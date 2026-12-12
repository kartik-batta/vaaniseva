"""Bounded, process-local synthetic demo sessions (not production IAM)."""
import hashlib
import hmac
import secrets
import re
from .persistence import PersistenceError, decode
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

COOKIE = "vaaniseva_session"
TTL = 7200
MAX_SESSIONS = 32
MAX_REQUESTS = 240
MAX_LIVE = 8
MAX_VISITS = 64


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Session:
    workspace: Any
    role: str
    expires: float
    requests: deque = field(default_factory=deque)
    active: int = 0
    revoked: bool = False
    exclusive: bool = False

    def valid(self):
        return not self.revoked and time.monotonic() < self.expires

    def allow_request(self):
        now = time.monotonic()
        while self.requests and self.requests[0] <= now - 60:
            self.requests.popleft()
        if len(self.requests) >= MAX_REQUESTS:
            return False
        self.requests.append(now)
        return True


class Sessions:
    def __init__(self):
        self.entries = {}
        self.attempts = deque()
        self.live = 0

    def get(self, token):
        if not token or len(token) > 128:
            return None
        session = self.entries.get(digest(token))
        return session if session and session.valid() else None

    def login_allowed(self):
        now = time.monotonic()
        while self.attempts and self.attempts[0] <= now - 60:
            self.attempts.popleft()
        if len(self.attempts) >= 30:
            return False
        self.attempts.append(now)
        return True

    def prune(self):
        for key, session in list(self.entries.items()):
            if not session.valid() and not session.active:
                session.workspace.cleanup()
                del self.entries[key]

    def issue(self, workspace, role):
        token = secrets.token_urlsafe(32)
        session = Session(workspace, role, time.monotonic() + TTL)
        self.entries[digest(token)] = session
        return token, session

    def revoke(self, session):
        session.revoked = True

    def rotate(self, token, session, role):
        del self.entries[digest(token)]
        session.revoked = True
        new, rotated = self.issue(session.workspace, role)
        rotated.expires = session.expires
        return new, rotated


class DurableSessions(Sessions):
    """Recover the same workspace for a still-valid cookie after process restart.

    The workspace prefix is only a locator; possession of the random cookie secret
    is required. Never expose its digest or payload in API responses.
    """
    def __init__(self, repository, factory):
        super().__init__()
        self.repository = repository
        self.factory = factory

    def get(self, token):
        if not token or not re.fullmatch(r"[a-f0-9]{32}\.[A-Za-z0-9_-]{43}", token):
            return None
        workspace_id = token.split(".", 1)[0]
        record = self.repository.load(workspace_id)
        if not record:
            return None
        state = decode(record.payload)
        auth = state.get("auth") or {}
        if (auth.get("revoked") or auth.get("role") not in {"asha", "anm", "admin"}
                or not isinstance(auth.get("expires_at"), (int, float)) or auth["expires_at"] <= time.time()
                or not hmac.compare_digest(str(auth.get("digest", "")), digest(token))):
            return None
        key = digest(token)
        cached = self.entries.get(key)
        if cached and cached.valid() and cached.workspace.store.version == record.version and not cached.workspace.store.unavailable:
            return cached
        if cached and cached.active:
            raise PersistenceError("Workspace changed during active operation; reconnect")
        if not cached and len(self.entries) >= MAX_SESSIONS:
            raise PersistenceError("Demo capacity reached")
        workspace = self.factory(workspace_id, record)
        session = Session(workspace, auth["role"], time.monotonic() + auth["expires_at"] - time.time())
        self.entries[key] = session
        return session

    def issue(self, workspace, role):
        token = f"{workspace.id}.{secrets.token_urlsafe(32)}"
        expires_at = time.time() + TTL
        with workspace.store.atomic():
            workspace.auth = {"digest": digest(token), "role": role, "expires_at": expires_at, "revoked": False}
        session = Session(workspace, role, time.monotonic() + TTL)
        self.entries[digest(token)] = session
        return token, session

    def rotate(self, token, session, role):
        workspace = session.workspace
        new = f"{workspace.id}.{secrets.token_urlsafe(32)}"
        with workspace.store.atomic():
            workspace.auth = {**workspace.auth, "digest": digest(new), "role": role}
        del self.entries[digest(token)]
        session.revoked = True
        rotated = Session(workspace, role, session.expires)
        self.entries[digest(new)] = rotated
        return new, rotated

    def revoke(self, session):
        with session.workspace.store.atomic():
            session.workspace.auth = {**session.workspace.auth, "revoked": True}
        session.revoked = True


def role_for(code, settings):
    if not isinstance(code, str) or not code or len(code) > 256:
        return None
    matches = [role for role, expected in (("asha", settings.access_code),
               ("anm", settings.anm_access_code), ("admin", settings.admin_access_code))
               if expected and hmac.compare_digest(code.encode(), expected.encode())]
    return matches[0] if len(matches) == 1 else None


def roles_for(path, method):
    if path in {"/api/session", "/api/logout"}:
        return {"asha", "anm", "admin"}
    if path == "/api/demo/reset" or path.startswith(("/api/sim/", "/api/eval/")):
        return {"admin"}
    if path in {"/api/metrics", "/api/audit"}:
        return {"admin"}
    if path == "/api/observability/export" and method == "GET":
        return {"admin"}
    if path.startswith("/api/actions/followup/") and method == "POST":
        return {"anm", "admin"}
    if path.startswith("/api/actions/"):
        return {"admin"}
    if path.startswith("/api/alerts/"):
        return {"anm", "admin"}
    if method == "GET" and (path in {"/api/dashboard", "/api/events", "/api/incentives"}
                            or path.startswith("/api/fhir/")):
        return {"asha", "anm", "admin"}
    if path.startswith("/api/visits/") and path.endswith("/publish"):
        return {"admin"}
    if path.startswith("/api/visits/") and path.endswith("/publication") and method == "GET":
        return {"asha", "anm", "admin"}
    if path == "/api/beneficiaries" or path.startswith(("/api/visits/", "/api/offline/")):
        return {"asha", "admin"}
    return set()
