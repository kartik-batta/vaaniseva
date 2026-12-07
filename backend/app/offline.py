"""Offline voice notes (VS-16).

When the connection is too weak for a live conversation, the ASHA records the
visit as a voice note. The phone keeps it until it is back online, then uploads
it here. Gemini (non-live) extracts the same visit fields the live agent uses;
the draft then waits for the ASHA to review and confirm it on screen. Nothing
is saved without that confirmation, and the rules engine still decides flags.
"""
from __future__ import annotations

import copy
import hashlib
import re
from .persistence import Conflict
import json
from pathlib import Path
from typing import Any, Awaitable, Callable

from google.genai import types

from .config import Settings
from .fhir import new_id, now_iso
from .security import redact
from .store import Store
from .tools import ToolRouter, declarations

EXTRACT_PROMPT = """This is a voice note recorded by an ASHA health worker in India after a home visit.
She may speak Hindi, Hinglish, Tamil, Tanglish or another Indian language, with background noise.

Return JSON only:
- transcript: what she said, in the script she used
- beneficiary_query: ONLY the MCP card number if she said one (digits, e.g. "3820"), otherwise only the name.
  No other words.
- visit_type: "anc" for a pregnancy visit, "hbnc" for a newborn visit
- every visit field she clearly stated. If she corrected a value, use the corrected one.
  Hindi numbers that sound alike: saat = 7, saath = 60, sattar = 70; chhappan = 56.
  Use null for every field she did not say. Never guess. For danger_signs or newborn_danger_signs, return [] only if she explicitly reports none.
"""

Generate = Callable[..., Awaitable[Any]]


def extraction_schema() -> types.Schema:
    update = next(d for d in declarations() if d.name == "update_visit")
    props = copy.deepcopy(update.parameters.properties)
    # Structured output only reliably fills *required* keys, so every visit field is required but
    # nullable: the model must answer each one, with null when the ASHA did not say it.
    for schema in props.values():
        schema.nullable = True
    props["transcript"] = types.Schema(type="STRING", description="Verbatim transcript")
    props["beneficiary_query"] = types.Schema(type="STRING", description="Name or MCP card number as said")
    return types.Schema(type="OBJECT", properties=props, required=list(props))


def default_generate(s: Settings) -> Generate:
    from .genai_client import make_client

    client = make_client(s.api_key, s.use_vertex)
    return client.aio.models.generate_content


async def extract(wav: bytes, s: Settings, generate: Generate | None = None) -> dict[str, Any]:
    generate = generate or default_generate(s)
    resp = await generate(
        model=s.offline_model,
        contents=[types.Content(role="user", parts=[types.Part.from_bytes(data=wav, mime_type="audio/wav"),
                                                    types.Part(text=EXTRACT_PROMPT)])],
        config=types.GenerateContentConfig(response_mime_type="application/json",
                                           response_schema=extraction_schema(), temperature=0),
    )
    return json.loads(resp.text)


class OfflineNotes:
    VISIT_FIELDS = set(extraction_schema().properties) - {"transcript", "beneficiary_query"}

    def __init__(self, store: Store, settings: Settings, get_router: Callable[[str, str], ToolRouter],
                 generate: Generate | None = None) -> None:
        self.store = store
        self.s = settings
        self.get_router = get_router
        self.generate = generate
        self.notes: dict[str, dict[str, Any]] = {}

    @property
    def folder(self) -> Path:
        return self.s.data_dir / "offline"

    async def ingest(self, wav: bytes, asha_id: str, recorded_at: str | None, client_note_id: str | None = None) -> dict[str, Any]:
        if client_note_id is not None and not re.fullmatch(r"[a-f0-9-]{36}", client_note_id):
            raise ValueError("Invalid client note ID")
        note_id = client_note_id or new_id()
        audio_hash = hashlib.sha256(wav).hexdigest()
        if note_id in self.notes:
            existing = self.notes[note_id]
            if existing.get("audio_sha256") != audio_hash:
                raise Conflict("Client note ID already used with different audio")
            return self.view(existing)
        visit_id = f"offline-{note_id}"
        note = {"id": note_id, "visit_id": visit_id, "asha_id": asha_id, "recorded_at": recorded_at,
                "received_at": now_iso(), "status": "processing", "transcript": "", "error": None}
        note["audio_sha256"] = audio_hash
        with self.store.atomic():
            self.notes[note_id] = note
            router = self.get_router(visit_id, asha_id)
        if not self.store.repository:
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / f"{note_id}.wav").write_bytes(wav)
        # Durable mode processes the upload from memory and persists metadata only, never raw audio.
        try:
            data = await extract(wav, self.s, self.generate or default_generate(self.s))
        except Exception as exc:  # noqa: BLE001 - keep the note so it can be retried or entered by hand
            with self.store.atomic():
                note.update(status="failed", error=f"Extraction failed: {redact(exc)[:200]}")
            return self.view(note)
        with self.store.atomic():
            note["transcript"] = data.get("transcript", "")
        router.on_user_text(note["transcript"])
        found = await router.call("get_beneficiary_history", {"query": data.get("beneficiary_query", "")})
        if not found.get("ok") or not found.get("identity_verified"):
            with self.store.atomic():
                note.update(status="failed", error=found.get("error") or "Repeat the beneficiary name and MCP card in the note.")
            return self.view(note)
        fields = {k: v for k, v in data.items() if k in self.VISIT_FIELDS and v is not None and v != ""}
        with self.store.atomic():
            note["extracted_fields"] = sorted(fields)
            note["model_keys"] = sorted(data)
        updated = await router.call("update_visit", fields)
        if not updated.get("ok"):
            with self.store.atomic():
                note.update(status="failed", error=updated.get("error"))
            return self.view(note)
        with self.store.atomic():
            note["status"] = "needs_review"
            self.store.log("offline_note_ingested", note_id=note_id, visit_id=visit_id, asha_id=asha_id,
                           fields=sorted(fields))
        return self.view(note)

    async def edit(self, note_id: str, by: str, revision: str, fields: dict[str, Any]) -> dict[str, Any]:
        """Correct only a verified, unsaved note; no confirmation or identity change."""
        note = self.notes[note_id]
        router = self.get_router(note["visit_id"], note["asha_id"])
        async with router.call_lock:
            with self.store.atomic():
                if note["status"] != "needs_review" or router.saved_visit or not router.identity_verified:
                    return {"result": {"ok": False, "error": "Only a verified unsaved note can be edited."}, "note": self.view(note)}
                if revision != router.revision_token():
                    return {"result": {"ok": False, "error": "Draft changed; review the current revision before editing."}, "note": self.view(note)}
                if not fields or any(k not in self.VISIT_FIELDS - {"visit_type", "beneficiary_id"} or v is None for k,v in fields.items()):
                    return {"result": {"ok": False, "error": "Provide supported non-null measurements only."}, "note": self.view(note)}
                result = await router._t_update_visit(**fields)
                if result.get("ok"):
                    router.invalidate_input()
                    self.store.log("offline_draft_edited", note_id=note_id, visit_id=note["visit_id"], by=by,
                                   previous_revision=revision, revision=router.revision_token(), fields=result["updated"])
                return {"result": result, "note": self.view(note)}

    async def confirm(self, note_id: str, by: str, revision: str) -> dict[str, Any]:
        note = self.notes[note_id]
        router = self.get_router(note["visit_id"], note["asha_id"])
        if note["status"] not in {"needs_review", "saved"}:
            return {"result": {"ok": False, "error": "Note is not ready for review."}, "note": self.view(note)}
        def mark_saved():
            note["status"] = "saved"
        result = await router.confirm_by_tap(by, revision, on_saved=mark_saved)
        if result.get("ok"):
            (self.folder / f"{note_id}.wav").unlink(missing_ok=True)  # local-only raw audio deleted after confirmation
        return {"result": result, "note": self.view(note)}

    def view(self, note: dict[str, Any]) -> dict[str, Any]:
        router = self.get_router(note["visit_id"], note["asha_id"])
        return {**note, "durable": bool(self.store.repository), "visit": router.state() if router.beneficiary else None}

    def list(self) -> list[dict[str, Any]]:
        return [self.view(n) for n in sorted(self.notes.values(), key=lambda n: n["received_at"], reverse=True)]
