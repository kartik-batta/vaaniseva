"""Tools Gemini can call, and the router that executes them with safety gates.

Gemini decides *which* tool to call and *what* the ASHA said. The router
decides whether the call is allowed: it validates values, runs the rules
engine, refuses unconfirmed writes and de-duplicates repeated calls.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

from google.genai import types

from . import fhir, rules
from .actions import facility_availability
from .store import Store
from .confirmation import Confirmation, identity_matches, identity_conflict, spoken_confirmation, valid_field, transport_confirmation, explicit_negative_screening

MATERNAL_SIGNS = sorted(rules.MATERNAL_DANGER_SIGNS)
NEWBORN_SIGNS = sorted(rules.NEWBORN_DANGER_SIGNS)

SMS_TEMPLATES = {
    ("referral", "hi"): "DEMO: {name} ji, {facility} mein jaanch ke liye referral ka sujhav hai. Samay ki pushti nahi hui.",
    ("referral", "ta"): "DEMO: {name}, {facility}-il parisodhanai parindurai. Neram urudhi seyyappadavillai.",
    ("referral", "en"): "DEMO: {name}, referral to {facility} is proposed; appointment not confirmed.",
    ("anc_reminder", "hi"): "DEMO: {name} ji, apni agli ANC jaanch ka samay health worker se poochhein.",
    ("anc_reminder", "ta"): "DEMO: {name}, adutha ANC parisodhanai nerathai health worker-idam kelungal.",
    ("anc_reminder", "en"): "DEMO: {name}, ask your health worker about your next ANC check.",
}


def _obj(props: dict[str, Any], required: list[str] | None = None) -> types.Schema:
    return types.Schema(type="OBJECT", properties=props, required=required or [])


def _s(t: str, desc: str, **kw: Any) -> types.Schema:
    return types.Schema(type=t, description=desc, **kw)


def declarations(behavior: str | None = None) -> list[types.FunctionDeclaration]:
    beh = {"behavior": types.Behavior(behavior)} if behavior else {}
    return [
        types.FunctionDeclaration(
            name="get_beneficiary_history",
            description="Find the beneficiary by spoken name and MCP card number. Both must match the ASHA transcript "
                        "before a record can be saved. Ask for the missing identifier; never invent it.",
            parameters=_obj({"query": _s("STRING", "Name and MCP card number as spoken; one identifier only if that is all she said")}, ["query"]), **beh),
        types.FunctionDeclaration(
            name="update_visit",
            description="Record or correct fields of the current visit. Send only fields the ASHA said; call again "
                        "for every correction. Returns missing fields, validation issues and rule-based risk flags.",
            parameters=_obj({
                "visit_type": _s("STRING", "anc for pregnancy visit, hbnc for newborn visit", enum=["anc", "hbnc"]),
                "gestational_weeks": _s("NUMBER", "Weeks of pregnancy (month x 4.3 if a month is said)"),
                "bp_systolic": _s("NUMBER", "Systolic BP mmHg (first number)"),
                "bp_diastolic": _s("NUMBER", "Diastolic BP mmHg (second number)"),
                "hb_g_dl": _s("NUMBER", "Haemoglobin g/dL, e.g. 'saat point do' = 7.2"),
                "weight_kg": _s("NUMBER", "Mother's weight in kg"),
                "oedema": _s("BOOLEAN", "Swelling of feet/face (pair mein sujan)"),
                "danger_signs": types.Schema(type="ARRAY", description="Explicitly reported maternal danger signs; [] ONLY when ASHA confirms none; omit if unknown",
                                             items=types.Schema(type="STRING", enum=MATERNAL_SIGNS)),
                "ifa_tablets_given": _s("INTEGER", "IFA tablets given this visit"),
                "td_dose": _s("STRING", "Tetanus-diphtheria dose given", enum=["TD1", "TD2", "booster", "none"]),
                "newborn_age_days": _s("INTEGER", "Newborn age in days"),
                "newborn_weight_g": _s("NUMBER", "Newborn weight in grams"),
                "temperature_c": _s("NUMBER", "Newborn temperature in Celsius"),
                "resp_rate": _s("INTEGER", "Newborn breaths per minute"),
                "breastfeeding_ok": _s("BOOLEAN", "Is breastfeeding going well"),
                "newborn_danger_signs": types.Schema(type="ARRAY", description="Explicitly reported newborn danger signs; [] ONLY when ASHA confirms none; omit if unknown",
                                                     items=types.Schema(type="STRING", enum=NEWBORN_SIGNS)),
                "notes": _s("STRING", "Short free-text note in English"),
            }), **beh),
        types.FunctionDeclaration(
            name="begin_readback",
            description="Request the exact server-generated read-back for the current complete verified draft. "
                        "Speak its text verbatim, including every number, then stop and wait for explicit save permission.",
            parameters=_obj({}), **beh),
        types.FunctionDeclaration(
            name="save_visit",
            description="Save ONLY after begin_readback text was spoken verbatim in a completed turn and the ASHA "
                        "then explicitly said confirm save, haan save karo, or aamaa save pannunga. Never infer consent.",
            parameters=_obj({"confirmed": _s("BOOLEAN", "True only if the ASHA confirmed the read-back")},
                            ["confirmed"]), **beh),
        types.FunctionDeclaration(
            name="book_referral",
            description="Create a SIMULATED referral proposal for a saved high or emergency risk visit; not a confirmed booking.",
            parameters=_obj({
                "facility": _s("STRING", "Where to refer", enum=["PHC", "CHC", "District Hospital"]),
                "urgency": _s("STRING", "How soon", enum=["today", "within_24h", "routine"]),
                "reason": _s("STRING", "Short reason in English, from the risk flags"),
            }, ["facility", "urgency", "reason"]), **beh),
        types.FunctionDeclaration(
            name="request_transport",
            description="Create a SIMULATED 102 request for high/emergency risk after explicit transport-specific permission in the current completed user turn. Never claim dispatch.",
            parameters=_obj({"reason": _s("STRING", "Short reason in English")}, ["reason"]), **beh),
        types.FunctionDeclaration(
            name="notify_beneficiary",
            description="Queue a SIMULATED SMS and follow-up; referral message requires an existing referral proposal.",
            parameters=_obj({
                "message_type": _s("STRING", "Template", enum=["referral", "anc_reminder"]),
                "language": _s("STRING", "Mother's language", enum=["hi", "ta", "en"]),
            }, ["message_type"]), **beh),
        types.FunctionDeclaration(
            name="escalate_to_anm",
            description="Alert the supervising ANM when something needs a human decision.",
            parameters=_obj({"reason": _s("STRING", "Short reason in English")}, ["reason"]), **beh),
    ]


class ToolRouter:
    """Per-visit tool executor. One instance survives reconnects for the same visit id."""

    DEDUPE_WINDOW_S = 8.0

    def __init__(self, store: Store, asha_id: str = "asha-demo-01", visit_id: str | None = None) -> None:
        self.store = store
        self.asha_id = asha_id
        self.visit_id = visit_id or fhir.new_id()
        self.beneficiary: dict[str, Any] | None = None
        self.visit_type = "anc"
        self.draft: dict[str, Any] = {}
        self.saved_visit: dict[str, Any] | None = None
        self.user_text_since_update = ""
        self.recent_calls: dict[str, tuple[float, dict[str, Any]]] = {}
        self.cost_rs = 0.0
        self.alerted_emergency = False
        self.tap_confirmed_by: str | None = None
        self.confirmation = Confirmation()
        self.identity_verified = False
        self.identity_source: str | None = None
        self.identity_turn = ""
        self.identity_input_complete = False
        self.identity_overflow = False
        self.user_transcript_complete = False
        self.call_lock = asyncio.Lock()
        self.transport_revision: str | None = None
        self.transport_results: dict[str, Any] = {}
        self.notification_results: dict[str, Any] = {}
        self.transport_receipts: dict[str, Any] = {}

    def durable_state(self):
        return {"asha_id": self.asha_id, "beneficiary_id": (self.beneficiary or {}).get("id"),
                "visit_type": self.visit_type, "draft": self.draft, "identity_verified": self.identity_verified,
                "identity_source": self.identity_source,
                "revision_number": self.confirmation.revision_number, "saved": self.saved_visit is not None,
                "alerted_emergency": self.alerted_emergency, "cost_rs": self.cost_rs,
                "transport_results": self.transport_results, "transport_receipts": self.transport_receipts,
                "notification_results": self.notification_results}

    def restore_durable(self, state):
        self.asha_id = state["asha_id"]
        self.beneficiary = self.store.beneficiaries.get(state["beneficiary_id"])
        self.visit_type = state["visit_type"]
        self.draft = state["draft"]
        self.identity_verified = state["identity_verified"]
        self.identity_source = state.get("identity_source") if self.identity_verified else None
        self.saved_visit = next((v for v in self.store.visits if v["id"] == self.visit_id), None)
        if bool(self.saved_visit) != state["saved"]:
            raise ValueError("Inconsistent committed visit snapshot")
        self.confirmation.revision_number = state["revision_number"]
        self.alerted_emergency = state["alerted_emergency"]
        self.cost_rs = state["cost_rs"]
        self.transport_results = state["transport_results"]
        self.transport_receipts = state["transport_receipts"]
        self.notification_results = state["notification_results"]
        self.recent_calls.clear()
        self.invalidate_input()  # never restore pending voice consent or a resume handle

    def action_key(self, action):
        return hashlib.sha256(f"{self.visit_id}:{(self.beneficiary or {}).get('id')}:{action}".encode()).hexdigest()

    # ------------------------------------------------------------ transcripts
    def on_user_text(self, text: str, final: bool = True) -> None:
        if text and self.identity_input_complete:
            self.identity_turn = ""
            self.identity_overflow = False
        if len(self.identity_turn) + len(text) > 1500:
            self.identity_overflow = True
            self.identity_turn = ""
        elif not self.identity_overflow:
            self.identity_turn += text
        self.identity_input_complete = final
        self.transport_revision = None
        if final and not self.identity_overflow and transport_confirmation(self.identity_turn):
            self.transport_revision = self.revision_token()
        if text.strip() and self.confirmation.phase == "readback":
            self.invalidate_readback()
        elif self.confirmation.phase == "awaiting_confirmation":
            if text.strip() and self.user_transcript_complete:
                self.invalidate_readback()
                return
            if len(self.user_text_since_update) + len(text) > 400:
                self.invalidate_readback()
                return
            self.user_text_since_update += text
            self.user_transcript_complete = final

    def invalidate_readback(self) -> None:
        self.confirmation.invalidate()
        self.user_text_since_update = ""
        self.user_transcript_complete = False
        self.tap_confirmed_by = None

    def invalidate_input(self) -> None:
        """Connection loss or interruption revokes any in-flight action permission."""
        self.transport_revision = None
        self.identity_turn = ""
        self.identity_input_complete = False
        self.identity_overflow = False
        self.invalidate_readback()

    def on_agent_text(self, text: str) -> None:
        self.confirmation.observe(text)

    def on_agent_audio(self) -> None:
        if self.confirmation.phase == "readback":
            self.confirmation.audio_seen = True

    def on_turn_complete(self) -> None:
        if self.confirmation.phase == "readback":
            self.confirmation.complete_turn()
            self.user_text_since_update = ""
        elif self.confirmation.phase == "awaiting_confirmation":
            # The model answered without saving: do not carry permission to a later turn.
            self.invalidate_readback()
        self.identity_turn = ""
        self.identity_input_complete = False
        self.identity_overflow = False
        self.transport_revision = None

    def user_confirmed(self) -> bool:
        return (self.confirmation.phase == "awaiting_confirmation"
                and self.confirmation.revision == self.revision_token()
                and self.user_transcript_complete
                and spoken_confirmation(self.user_text_since_update))

    def revision_token(self) -> str:
        payload = [self.visit_id, self.confirmation.revision_number, self.visit_type,
                   (self.beneficiary or {}).get("id"), self.draft]
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def changed_revision(self) -> None:
        self.confirmation.revision_number += 1
        self.transport_revision = None
        self.invalidate_readback()

    async def _t_begin_readback(self) -> dict[str, Any]:
        if self.saved_visit or not self.identity_verified or not self.state()["complete"]:
            return {"ok": False, "error": "Verify both patient identifiers and complete the draft before read-back."}
        self.invalidate_readback()
        self.confirmation.begin(self.revision_token(), self.beneficiary, self.visit_type, self.draft)
        return {"ok": True, "revision": self.revision_token(), "text": self.confirmation.expected,
                "next_step": "Speak the exact text, then wait for explicit save permission."}

    # ---------------------------------------------------------------- dispatch
    async def call(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        async with self.call_lock:
            with self.store.atomic():
                return await self._call_locked(name, args)

    async def call_live(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        """Model-originated live calls have additional evidence requirements.

        Explicit form edits and deterministic simulation use their own entry
        points. Model arguments cannot select or bypass this guard.
        """
        async with self.call_lock:
            with self.store.atomic():
                fields = dict(args or {})
                withheld = []
                if name == "update_visit" and self.identity_verified:
                    key = "danger_signs" if self.visit_type == "anc" else "newborn_danger_signs"
                    negative_evidence = (
                        self.identity_input_complete and not self.identity_overflow
                        and explicit_negative_screening(self.identity_turn, self.visit_type)
                        and not self.draft.get(key)
                    )
                    # Complete an unknown screen from a final explicit report
                    # even if the model omitted the array. Never clear signs.
                    if (key not in fields and self.draft.get(key) is None
                            and negative_evidence
                            and not ({"danger_signs", "newborn_danger_signs"} & fields.keys())
                            and fields.get("breastfeeding_ok") is not False):
                        fields[key] = []
                    if fields.get(key) == [] and not (
                        self.identity_input_complete and not self.identity_overflow
                        and explicit_negative_screening(self.identity_turn, self.visit_type)
                        and not self.draft.get(key)
                    ):
                        fields.pop(key)
                        withheld.append(key)
                        # Preserve previously reported positive signs and never
                        # treat an unsupported negative as new screening evidence.
                        self.invalidate_readback()
                result = await self._call_locked(name, fields)
                if withheld:
                    result["withheld_fields"] = withheld
                    result["next_step"] = (
                        "Negative danger-sign screening was not established by the final user transcript. "
                        "Ask for an explicit report (for example, 'no danger signs' or "
                        "'koi danger sign nahi hai') or record the signs reported. "
                        "Do not claim screening is negative or begin readback on this basis. "
                        + result.get("next_step", "")
                    )
                    self.store.log("live_screening_withheld", visit_id=self.visit_id, fields=withheld)
                return result

    async def _call_locked(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = dict(args or {})
        key = hashlib.sha1(f"{self.revision_token()}:{name}:{json.dumps(args, sort_keys=True, default=str)}".encode()).hexdigest()
        now = time.monotonic()
        if key in self.recent_calls and now - self.recent_calls[key][0] < self.DEDUPE_WINDOW_S \
                and name not in {"get_beneficiary_history", "begin_readback", "update_visit", "save_visit"}:
            return {**self.recent_calls[key][1], "deduplicated": True}
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            result = {"ok": False, "error": f"unknown tool {name}"}
        else:
            try:
                result = await handler(**args)
            except TypeError as exc:
                result = {"ok": False, "error": f"bad arguments for {name}: {exc}"}
        if result.get("ok") and name not in {"get_beneficiary_history", "begin_readback", "update_visit", "save_visit"}:
            self.recent_calls[key] = (now, result)
        self.store.log("tool_call", visit_id=self.visit_id, tool=name, args=args, ok=result.get("ok", False))
        return result

    FOLLOW_UP_TOOLS = {"book_referral", "request_transport", "notify_beneficiary", "escalate_to_anm"}

    async def confirm_by_tap(self, by: str, revision: str, on_saved=None) -> dict[str, Any]:
        """Confirm exactly the offline draft displayed to the reviewer."""
        async with self.call_lock:
            with self.store.atomic():
                if revision != self.revision_token() or not self.identity_verified:
                    return {"ok": False, "error": "Draft changed or identity is unverified. Review it again."}
                self.tap_confirmed_by = by
                try:
                    result = await self._t_save_visit(confirmed=True)
                finally:
                    self.tap_confirmed_by = None
                if result.get("ok") and on_saved:
                    on_saved()
                self.store.log("tap_confirmation", visit_id=self.visit_id, by=by, ok=result.get("ok", False))
                return result

    def state(self) -> dict[str, Any]:
        a = rules.assess(self.draft, self.visit_type, (self.beneficiary or {}).get("visits"))
        assessed = a.to_dict()
        if self.saved_visit:
            # After saving, report what was saved. Re-assessing would compare the visit with itself
            # (it is now the newest history entry) and drop trend flags such as "BP rising".
            assessed.update(risk_level=self.saved_visit["risk_level"], risk_flags=self.saved_visit["risk_flags"])
        return {
            "visit_id": self.visit_id,
            "visit_type": self.visit_type,
            "asha_id": self.asha_id,
            "beneficiary": {k: self.beneficiary[k] for k in ("id", "name", "mcp_card", "village")}
            if self.beneficiary and self.identity_verified else None,
            "draft": dict(self.draft),
            "identity_verified": self.identity_verified,
            "identity_source": self.identity_source if self.identity_verified else None,
            "draft_revision": self.revision_token(),
            "confirmation_state": "committed" if self.saved_visit else self.confirmation.phase,
            "saved": self.saved_visit is not None,
            "confirmed_via": (self.saved_visit or {}).get("confirmed_via"),
            "confirmed_revision": (self.saved_visit or {}).get("confirmed_revision"),
            "bundle_id": (self.saved_visit or {}).get("bundle_id"),
            "incentive": (self.saved_visit or {}).get("incentive"),
            **assessed,
        }

    # ------------------------------------------------------------------ tools
    async def review_identity(self, text: str, revision: str) -> dict[str, Any]:
        """Explicit ASHA-reviewed text, never callable as a model tool.

        The user must verify both identifiers against the card. An incomplete
        provider transcript may be copied into the form but cannot authorize
        anything until the user submits the reviewed text.
        """
        async with self.call_lock:
            with self.store.atomic():
                if self.saved_visit or revision != self.revision_token():
                    return {"ok": False, "error": "Visit changed or is saved. Review the current record."}
                if self.identity_verified:
                    return {"ok": False, "error": "Identity already verified. Start a new visit to change patient."}
                if not isinstance(text, str) or not 1 <= len(text.strip()) <= 400:
                    return {"ok": False, "error": "Enter both the name and MCP card number."}
                matched = identity_matches(self.store.beneficiaries.values(), text, require_both=True)
                if len(matched) != 1 or identity_conflict(matched[0], text, text):
                    return {"ok": False, "error": "Name and MCP must uniquely match the same beneficiary. Check the card."}
                # Use the user's explicit reviewed text, not model arguments.
                self.invalidate_input()
                self.on_user_text(text, final=True)
                result = await self._t_get_beneficiary_history(text)
                self.invalidate_input()  # does not carry forward save/transport consent
                if result.get("identity_verified") is True:
                    self.identity_source = "user_review"
                    self.store.log("identity_reviewed", visit_id=self.visit_id,
                                   beneficiary_id=matched[0]["id"], by=self.asha_id,
                                   revision=self.revision_token(), source="user_review")
                    return {"ok": True, "identity_verified": True, "source": "user_review"}
                return {"ok": False, "error": "Identity not verified. Check both identifiers."}

    async def _t_get_beneficiary_history(self, query: str) -> dict[str, Any]:
        if self.saved_visit:
            return {"ok": False, "error": "Saved visit is locked. Start a new visit."}
        candidates = identity_matches(self.store.beneficiaries.values(), query)
        observed = identity_matches(self.store.beneficiaries.values(), self.identity_turn)
        if (len(candidates) != 1
                or identity_conflict(candidates[0], query, self.identity_turn)
                or (observed and any(b["id"] != candidates[0]["id"] for b in observed))):
            self.beneficiary = None
            self.identity_verified = False
            self.identity_source = None
            self.draft = {}
            self.alerted_emergency = False
            self.transport_results = {}
            self.notification_results.clear()
            self.changed_revision()
            return {"ok": False, "error": "No beneficiary uniquely matched; repeat name and MCP card together."}
        b = candidates[0]
        old_id = (self.beneficiary or {}).get("id")
        if old_id != b["id"]:
            self.draft = {"beneficiary_id": b["id"]}
            self.identity_verified = False
            self.identity_source = None
            self.alerted_emergency = False
            self.recent_calls.clear()
            self.transport_results = dict(self.transport_receipts.get(b["id"], {}))
            self.notification_results.clear()
            self.changed_revision()
        # Model tool arguments alone never establish identity; use the observed ASHA text.
        verified = identity_matches(self.store.beneficiaries.values(), self.identity_turn, require_both=True)
        if (self.identity_input_complete and not self.identity_overflow
                and len(verified) == 1 and verified[0]["id"] == b["id"]):
            if not self.identity_verified:
                self.changed_revision()
                self.identity_source = "completed_input"
            self.identity_verified = True
        self.beneficiary = b
        self.draft["beneficiary_id"] = b["id"]
        self.visit_type = "hbnc" if b["type"] == "newborn" else "anc"
        if not self.identity_verified:
            return {"ok": True, "identity_verified": False, "visit_type": self.visit_type,
                    "next_step": "Ask the ASHA to type or repeat both name and MCP card number together. Do not reveal the missing identifier."}
        return {"ok": True, "identity_verified": True,
                "beneficiary": {k: b.get(k) for k in ("id", "name", "mcp_card", "village", "age", "type")},
                "visit_type": self.visit_type, "previous_visits": b["visits"][:3]}

    def _alert_reported_emergency(self, fields: dict[str, Any]) -> None:
        """Do not lose an explicit emergency sign when a different slot is malformed."""
        if not self.identity_verified or not self.beneficiary or self.alerted_emergency:
            return
        key = "danger_signs" if self.visit_type == "anc" else "newborn_danger_signs"
        allowed = rules.MATERNAL_DANGER_SIGNS if self.visit_type == "anc" else rules.NEWBORN_DANGER_SIGNS
        signs = rules.reported_signs(fields.get(key), allowed)
        emergency = sorted(s for s in signs if allowed[s][0] == "emergency")
        if emergency:
            self.alerted_emergency = True
            self.store.add_alert(self.beneficiary, "emergency",
                                 "; ".join(allowed[s][1] for s in emergency), self.asha_id, self.action_key("emergency"))

    async def _t_update_visit(self, **fields: Any) -> dict[str, Any]:
        if not self.beneficiary:
            return {"ok": False, "error": "Identify the beneficiary first with get_beneficiary_history."}
        if self.saved_visit:
            return {"ok": False, "error": "This visit is already saved. Start a new visit for changes."}
        if not self.identity_verified:
            return {"ok": False, "error": "Verify patient name and MCP card before recording patient-specific measurements."}
        expected_type = "hbnc" if self.beneficiary["type"] == "newborn" else "anc"
        if fields.get("visit_type", expected_type) != expected_type:
            self.invalidate_input()
            self._alert_reported_emergency(fields)
            return {"ok": False, "error": "Visit type does not match the verified beneficiary."}
        fields.pop("visit_type", None)
        cross_type = ({"newborn_age_days", "newborn_weight_g", "temperature_c", "resp_rate", "breastfeeding_ok", "newborn_danger_signs"}
                      if expected_type == "anc" else {"gestational_weeks", "bp_systolic", "bp_diastolic", "hb_g_dl", "weight_kg", "oedema", "danger_signs", "ifa_tablets_given", "td_dose"})
        if any(k in cross_type and v is not None for k, v in fields.items()):
            self.invalidate_input()
            self._alert_reported_emergency(fields)
            return {"ok": False, "error": "Fields belong to a different visit type."}
        allowed = next(d for d in declarations() if d.name == "update_visit").parameters.properties
        if any(k not in allowed for k in fields):
            self.invalidate_input()
            self._alert_reported_emergency(fields)
            return {"ok": False, "error": "Unknown or protected visit field."}
        # Never allow non-finite values or incorrect JSON types into the record.
        if any(v is not None and not valid_field(allowed[k], v) for k, v in fields.items()):
            self.invalidate_input()
            self._alert_reported_emergency(fields)
            return {"ok": False, "error": "Invalid field type or enum; repeat the measurement."}
        changed = {k: v for k, v in fields.items() if v is not None}
        actual = {k: v for k, v in changed.items() if k not in self.draft or self.draft[k] != v}
        if actual:
            self.draft.update(actual)
            self.changed_revision()
        st = self.state()
        if st["risk_level"] == "emergency" and not self.alerted_emergency:
            self.alerted_emergency = True
            reasons = "; ".join(f["message"] for f in st["risk_flags"] if f["severity"] == "emergency")
            self.store.add_alert(self.beneficiary, "emergency", reasons, self.asha_id, self.action_key("emergency"))
        self.store.publish("draft", {"visit": st})
        guidance = ("Call begin_readback and speak its exact text; ask for explicit save permission." if st["complete"]
                    else f"Ask only for: {', '.join(st['missing_fields'] + st['issues'])}.")
        if any(issue.startswith("weight_kg=") for issue in st["issues"]):
            guidance = ("Repeat the maternal weight in digits; do not infer 60 from 7 or change it without a new report. " + guidance)
        if st["risk_level"] == "emergency":
            guidance = ("EMERGENCY signs present. The ANM has been alerted. Tell the ASHA calmly to arrange urgent "
                        "care now. If the ASHA wants the simulated 102 workflow, ask her to say 'confirm 102 transport'. "
                        "Never claim that a real ambulance has been requested or dispatched. "
                        + guidance)
        return {"ok": True, "updated": list(actual), "deduplicated": not bool(actual), **st, "next_step": guidance}

    async def _t_save_visit(self, confirmed: bool = False) -> dict[str, Any]:
        if self.saved_visit:
            return {"ok": True, "already_saved": True, "visit": self.saved_visit}
        st = self.state()
        if not self.beneficiary or not self.identity_verified or not st["complete"]:
            return {"ok": False, "error": "Visit is incomplete", "missing_fields": st["missing_fields"],
                    "issues": st["issues"]}
        if confirmed is not True or not (self.user_confirmed() or self.tap_confirmed_by):
            return {"ok": False, "error": "Not saved: complete the exact read-back and wait for explicit save permission."}
        confirmed_revision = self.revision_token()
        confirmed_by_tap = bool(self.tap_confirmed_by)
        confirmation_text = f"tap by {self.tap_confirmed_by}" if confirmed_by_tap else self.user_text_since_update
        bundle = fhir.build_visit_bundle(self.beneficiary, self.draft, self.visit_type, st["risk_flags"],
                                         self.asha_id)
        refs = await self.store.fhir.transaction(bundle)
        encounter_id = next(r.split("/")[1] for r in refs if r.startswith("Encounter/"))
        visit = {"id": self.visit_id, "visit_type": self.visit_type, "beneficiary_id": self.beneficiary["id"],
                 "name": self.beneficiary["name"], "village": self.beneficiary.get("village"),
                 "slots": dict(self.draft), "risk_level": st["risk_level"], "risk_flags": st["risk_flags"],
                 "bundle_id": bundle["id"], "encounter_id": encounter_id, "saved_at": fhir.now_iso(),
                 "asha_id": self.asha_id, "cost_rs": round(self.cost_rs, 2), "actions": [],
                 "confirmed_via": "screen tap (offline note)" if confirmed_by_tap else "voice",
                 "confirmed_revision": confirmed_revision,
                 "identity_source": self.identity_source,
                 "ruleset_version": rules.RULESET_VERSION,
                 "ruleset_review_status": rules.RULESET_REVIEW_STATUS,
                 "screening_status": st["screening_status"], "unassessed_fields": st["unassessed_fields"]}
        self.saved_visit = visit
        self.confirmation.invalidate()
        self.store.visits.append(visit)
        self.beneficiary["visits"].insert(0, {"date": visit["saved_at"][:10], "visit_type": self.visit_type,
                                              **{k: v for k, v in self.draft.items() if k != "beneficiary_id"}})
        registers = self.store.fan_out_registers(self.beneficiary, visit)
        incentive = self.store.add_incentive(self.asha_id, visit)
        visit["incentive"] = {"id": incentive["id"], "amount_rs": incentive["amount_rs"]}
        visit["actions"] += [f"FHIR bundle saved ({len(refs)} resources)",
                             *[f"Queued to {r['target']}" for r in registers],
                             f"Incentive logged: Rs {incentive['amount_rs']}"]
        if st["risk_level"] in ("high", "emergency") and not (st["risk_level"] == "emergency" and self.alerted_emergency):
            self.store.add_alert(self.beneficiary, st["risk_level"],
                                 "; ".join(f["message"] for f in st["risk_flags"]), self.asha_id, self.action_key(st["risk_level"]))
        self.store.log("visit_saved", visit_id=self.visit_id, beneficiary_id=self.beneficiary["id"],
                       risk=st["risk_level"], bundle_id=bundle["id"],
                       confirmation=confirmation_text[-80:], revision=confirmed_revision, ruleset_version=rules.RULESET_VERSION)
        self.store.publish("visit_saved", {"visit": visit})
        nxt = ("High-risk: offer a simulated referral proposal, then a simulated SMS. Urgent care must not wait." if st["risk_level"] in ("high", "emergency")
               else "Tell the ASHA the visit is saved. For ANC only, offer a simulated reminder SMS.")
        return {"ok": True, "saved": True, "fhir_resources": len(refs), "risk_level": st["risk_level"],
                "risk_flags": st["risk_flags"], "next_step": nxt}

    def _require_saved(self) -> dict[str, Any] | None:
        if not self.saved_visit or not self.identity_verified or not self.beneficiary or self.saved_visit["beneficiary_id"] != self.beneficiary["id"]:
            return {"ok": False, "error": "Save the verified visit first (read back and get confirmation)."}
        return None

    def _action_reason(self) -> str:
        flags = self.state()["risk_flags"]
        return "; ".join(f["message"] for f in flags if f["severity"] in {"high", "emergency"})

    async def _t_book_referral(self, facility: str, urgency: str, reason: str) -> dict[str, Any]:
        # Closed aliases for equivalent tool values; no inferred urgency.
        if isinstance(urgency, str):
            urgency = {"within 24h": "within_24h", "within 24 h": "within_24h",
                       "within 24 hours": "within_24h"}.get(urgency.strip().casefold(), urgency)
        if (err := self._require_saved()):
            return err
        risk = self.saved_visit["risk_level"]
        if risk not in {"high", "emergency"}:
            return {"ok": False, "error": "Referral proposal requires a saved high/emergency risk visit."}
        if facility not in ("PHC", "CHC", "District Hospital") or urgency not in ("today", "within_24h"):
            return {"ok": False, "error": "Invalid facility or urgency for a high-risk referral."}
        if risk == "emergency" and urgency != "today":
            return {"ok": False, "error": "Emergency: arrange urgent care now, not a delayed referral."}
        if existing := self.saved_visit.get("referral"):
            if (existing["facility"], existing["urgency"]) != (facility, urgency):
                return {"ok": False, "error": "Referral proposal already exists; supervisor amendment required."}
            return {"ok": True, "deduplicated": True, "simulated": True, **existing}
        appt = fhir.build_appointment(self.beneficiary["id"], self.saved_visit["encounter_id"], facility, urgency,
                                      self._action_reason())
        ref = await self.store.fhir.create(appt)
        proposal = {"appointment": ref, "facility": facility, "start": appt["start"], "urgency": urgency,
                    "status": "proposed (mock)", "availability": facility_availability(facility)}
        self.saved_visit["referral"] = proposal
        self.saved_visit["actions"].append(f"Simulated referral proposed: {facility} (not booked)")
        self.store.publish("action", {"visit_id": self.visit_id, "action": "referral", "ref": ref, "simulated": True})
        return {"ok": True, "simulated": True, **proposal}

    async def request_transport_by_tap(self, revision: str) -> dict[str, Any]:
        """Explicit offline review-screen action, bound to the saved revision."""
        async with self.call_lock:
            with self.store.atomic():
                if (not self.saved_visit or self.saved_visit.get("confirmed_via") != "screen tap (offline note)"
                        or revision != self.revision_token()):
                    return {"ok": False, "error": "Review the exact saved offline record before authorizing transport."}
                return await self._transport(authorized=True, via="offline screen")

    async def _t_request_transport(self, reason: str) -> dict[str, Any]:
        authorized = (self.transport_revision == self.revision_token() and self.identity_input_complete
                      and transport_confirmation(self.identity_turn))
        self.transport_revision = None
        return await self._transport(authorized=authorized, via="explicit voice/text")

    async def _transport(self, authorized: bool, via: str) -> dict[str, Any]:
        if not self.beneficiary or not self.identity_verified:
            return {"ok": False, "error": "Verify the beneficiary first."}
        if self.state()["risk_level"] not in ("high", "emergency"):
            return {"ok": False, "error": "Transport requires high/emergency risk flags."}
        if self.transport_results:
            return {"ok": True, "deduplicated": True, **self.transport_results}
        if not authorized:
            return {"ok": False, "error": "Ask for explicit transport permission: confirm 102 transport."}
        reason = self._action_reason()
        sr = fhir.build_transport_request(self.beneficiary["id"], reason)
        ref = await self.store.fhir.create(sr)
        item = self.store.dispatch_102(self.beneficiary, reason, self.visit_id, self.revision_token(), self.asha_id)
        result = {"simulated": True, "status": "requested (mock)", "service_request": ref,
                  "dispatch_id": item["id"], "pickup": item["pickup"]}
        self.transport_results = result
        self.transport_receipts[self.beneficiary["id"]] = dict(result)
        if self.saved_visit:
            self.saved_visit["actions"].append("Simulated 102 request (no ambulance dispatched)")
        self.store.log("transport_authorized", visit_id=self.visit_id, beneficiary_id=self.beneficiary["id"],
                       revision=self.revision_token(), via=via, simulated=True)
        self.store.publish("action", {"visit_id": self.visit_id, "action": "transport", "ref": ref, "simulated": True})
        return {"ok": True, **result}

    async def _t_notify_beneficiary(self, message_type: str, language: str | None = None) -> dict[str, Any]:
        if (err := self._require_saved()):
            return err
        lang = language or self.beneficiary.get("language", "hi")
        if message_type not in ("referral", "anc_reminder") or lang not in ("hi", "ta", "en"):
            return {"ok": False, "error": "Unknown notification template or language."}
        ref = self.saved_visit.get("referral") or {}
        if message_type == "referral" and not ref:
            return {"ok": False, "error": "Create a referral proposal before a referral notification."}
        if message_type == "anc_reminder" and (self.visit_type != "anc" or self.saved_visit["risk_level"] in ("high", "emergency")):
            return {"ok": False, "error": "Routine ANC reminder is not appropriate for this visit."}
        if message_type in self.notification_results:
            return {"ok": True, "deduplicated": True, **self.notification_results[message_type]}
        text = SMS_TEMPLATES[(message_type, lang)].format(name=self.beneficiary["name"].split()[0],
                                                         facility=ref.get("facility", "PHC"))
        await self.store.fhir.create(fhir.build_communication(self.beneficiary["id"], text, lang))
        sms = self.store.send_sms(self.beneficiary, text, self.saved_visit)
        follow = self.store.schedule_followup(self.beneficiary, 48, f"Check {message_type} outcome", self.saved_visit)
        result = {"simulated": True, "status": "queued (mock)", "sms_id": sms["id"], "followup_due": follow["due"]}
        self.notification_results[message_type] = result
        self.saved_visit["actions"] += ["Simulated SMS queued", "Mock follow-up task in 48 h"]
        self.store.publish("action", {"visit_id": self.visit_id, "action": "sms", "simulated": True})
        return {"ok": True, **result}

    async def _t_escalate_to_anm(self, reason: str) -> dict[str, Any]:
        if not self.beneficiary or not self.identity_verified:
            return {"ok": False, "error": "Verify the beneficiary first; urgent care must not wait."}
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            return {"ok": False, "error": "Provide a short reason for human review."}
        alert = self.store.add_alert(self.beneficiary, self.state()["risk_level"], reason, self.asha_id,
                                     self.action_key("manual:" + reason.strip().casefold()))
        return {"ok": True, "alert_id": alert["id"]}
