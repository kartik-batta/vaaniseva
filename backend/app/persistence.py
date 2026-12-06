"""Versioned atomic synthetic workspace repository.

Single bounded document; no external provider calls inside conditional writes.
The payload is JSON bytes to preserve list order and string keys exactly.
"""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from typing import Protocol

SCHEMA = 1
MAX_BYTES = 750_000  # leave headroom under Firestore's 1 MiB limit


class PersistenceError(RuntimeError):
    pass


class Conflict(PersistenceError):
    pass


class CapacityExceeded(PersistenceError):
    pass


@dataclass(frozen=True)
class Record:
    version: int
    payload: bytes


class Repository(Protocol):
    def load(self, workspace_id: str) -> Record | None: ...
    def compare_and_swap(self, workspace_id: str, expected: int, payload: bytes) -> Record: ...


def encode(state: dict) -> bytes:
    try:
        data = json.dumps({"schema": SCHEMA, "state": state}, ensure_ascii=False,
                          allow_nan=False, separators=(",", ":"), sort_keys=True).encode()
    except (ValueError, TypeError, OverflowError) as exc:
        raise PersistenceError("Workspace contains invalid data") from exc
    if len(data) > MAX_BYTES:
        raise CapacityExceeded("Workspace storage limit reached; no change committed")
    return data


def decode(payload: bytes) -> dict:
    try:
        d = json.loads(payload)
        if d["schema"] != SCHEMA or not isinstance(d["state"], dict):
            raise ValueError("unsupported schema")
        return d["state"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PersistenceError("Invalid or unsupported workspace snapshot") from exc


def validate_id(workspace_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", workspace_id):
        raise PersistenceError("Invalid workspace identifier")


class MemoryRepository:
    """Explicit fake for tests; never selected as a durable deployment backend."""
    def __init__(self):
        self.records: dict[str, Record] = {}
        self.lock = threading.Lock()

    def load(self, workspace_id):
        validate_id(workspace_id)
        with self.lock:
            return self.records.get(workspace_id)

    def compare_and_swap(self, workspace_id, expected, payload):
        validate_id(workspace_id)
        if len(payload) > MAX_BYTES:
            raise CapacityExceeded("Workspace storage limit reached")
        with self.lock:
            old = self.records.get(workspace_id)
            if (old.version if old else -1) != expected:
                raise Conflict("Workspace changed; reopen before retrying")
            result = Record(expected + 1, bytes(payload))
            self.records[workspace_id] = result
            return result


class FirestoreRepository:
    """ADC-backed optimistic transaction via a document update-time precondition."""
    def __init__(self, project, database="(default)", collection="vaaniseva_workspaces_v1", client=None):
        if not project or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", collection):
            raise PersistenceError("Explicit Firestore project and valid collection required")
        if client is None:
            from google.cloud import firestore
            client = firestore.Client(project=project, database=database)
        self.client = client
        self.collection = collection

    def ref(self, workspace_id):
        validate_id(workspace_id)
        return self.client.collection(self.collection).document(workspace_id)

    def load(self, workspace_id):
        try:
            snap = self.ref(workspace_id).get(retry=None, timeout=5)
            if not snap.exists:
                return None
            d = snap.to_dict()
            version, payload = d["version"], d["payload"]
            if type(version) is not int or version < 0 or not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
                raise PersistenceError("Invalid persisted workspace")
            return Record(version, payload)
        except PersistenceError:
            raise
        except Exception as exc:
            raise PersistenceError("Workspace storage unavailable") from exc

    def compare_and_swap(self, workspace_id, expected, payload):
        from google.api_core.exceptions import AlreadyExists, FailedPrecondition, NotFound, Conflict as ApiConflict

        if len(payload) > MAX_BYTES:
            raise CapacityExceeded("Workspace storage limit reached")
        data = {"version": expected + 1, "payload": payload}
        try:
            ref = self.ref(workspace_id)
            if expected == -1:
                ref.create(data, retry=None, timeout=5)
            else:
                snap = ref.get(retry=None, timeout=5)
                if not snap.exists or snap.to_dict().get("version") != expected:
                    raise Conflict("Workspace changed; reopen before retrying")
                option = self.client.write_option(last_update_time=snap.update_time)
                ref.update(data, option=option, retry=None, timeout=5)
            return Record(expected + 1, payload)
        except (AlreadyExists, FailedPrecondition, NotFound, ApiConflict) as exc:
            raise Conflict("Workspace changed; reopen before retrying") from exc
        except PersistenceError:
            raise
        except Exception as exc:
            # An RPC timeout can mean the write committed. Do not replay blindly.
            raise PersistenceError("Commit outcome unknown; reopen workspace before retrying") from exc
