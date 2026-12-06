"""Bounded, process-local synthetic demo sessions (not production IAM)."""
import hashlib
import hmac
import secrets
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

    def rotate(self, token, session, role):
        del self.entries[digest(token)]
        session.revoked = True
        new, rotated = self.issue(session.workspace, role)
        rotated.expires = session.expires
        return new, rotated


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
    if path.startswith("/api/alerts/"):
        return {"anm", "admin"}
    if method == "GET" and (path in {"/api/dashboard", "/api/events", "/api/incentives"}
                            or path.startswith("/api/fhir/")):
        return {"asha", "anm", "admin"}
    if path == "/api/beneficiaries" or path.startswith(("/api/visits/", "/api/offline/")):
        return {"asha", "admin"}
    return set()
