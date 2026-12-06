"""Tools Gemini can call, and the router that executes them with safety gates.

Gemini decides *which* tool to call and *what* the ASHA said. The router
decides whether the call is allowed: it validates values, runs the rules
engine, refuses unconfirmed writes and de-duplicates repeated calls.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any

from google.genai import types

from . import fhir, rules
from .store import Store

MATERNAL_SIGNS = sorted(rules.MATERNAL_DANGER_SIGNS)
NEWBORN_SIGNS = sorted(rules.NEWBORN_DANGER_SIGNS)

# Confirmation words in romanised Hindi/Tamil/English and in native script.
AFFIRM = re.compile(
    r"(\bhaa?n?\b|\bha+n\b|\byes\b|\bsave\b|\bth?ee?k hai\b|\bsahi\b|\bok(ay)?\b|\bcorrect\b|"
    r"\baa?ma+\b|\bse?ri\b|हाँ|हां|ठीक|सही|ஆமா|ஆமாம்|சரி)", re.IGNORECASE)
NEGATE = re.compile(r"(\bnahi+n?\b|\bnahin\b|\bno\b|\bnope\b|\bruko\b|\bwait\b|\billa\b|नहीं|नही|रुको|இல்ல|வேண்டாம்)",
                    re.IGNORECASE)

SMS_TEMPLATES = {
    ("referral", "hi"): "VaaniSeva: {name} ji, aapki jaanch ke liye {facility} mein {when} ka samay tay hai. "
                        "Kripya zaroor jaayein. Khoon behna, tez sir dard ya jhatke ho to turant 108 par call karein.",
    ("referral", "ta"): "VaaniSeva: {name}, {facility}-il {when} sandhippu pathivu seyyappattullathu. "
                        "Avasara nilaiyil 108-ai azhaikkavum.",
    ("referral", "en"): "VaaniSeva: {name}, your check-up at {facility} is booked for {when}. "
                        "In an emergency call 108.",
    ("anc_reminder", "hi"): "VaaniSeva: {name} ji, aapki agli ANC jaanch jald hai. IFA goli roz lein.",
    ("anc_reminder", "ta"): "VaaniSeva: {name}, ungal adutha ANC parisodhanai viraivil. IFA maathirai dhinamum edungal.",
    ("anc_reminder", "en"): "VaaniSeva: {name}, your next ANC check is due soon. Take IFA tablets daily.",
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
            description="Find the mother or newborn by name or MCP card number and return earlier visits. "
                        "Call this as soon as the ASHA names the beneficiary.",
            parameters=_obj({"query": _s("STRING", "Name or MCP card number as spoken")}, ["query"]), **beh),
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
                "danger_signs": types.Schema(type="ARRAY", description="Maternal danger signs reported",
                                             items=types.Schema(type="STRING", enum=MATERNAL_SIGNS)),
                "ifa_tablets_given": _s("INTEGER", "IFA tablets given this visit"),
                "td_dose": _s("STRING", "Tetanus-diphtheria dose given", enum=["TD1", "TD2", "booster", "none"]),
                "newborn_age_days": _s("INTEGER", "Newborn age in days"),
                "newborn_weight_g": _s("NUMBER", "Newborn weight in grams"),
                "temperature_c": _s("NUMBER", "Newborn temperature in Celsius"),
                "resp_rate": _s("INTEGER", "Newborn breaths per minute"),
                "breastfeeding_ok": _s("BOOLEAN", "Is breastfeeding going well"),
                "newborn_danger_signs": types.Schema(type="ARRAY", description="Newborn danger signs reported",
                                                     items=types.Schema(type="STRING", enum=NEWBORN_SIGNS)),
                "notes": _s("STRING", "Short free-text note in English"),
            }), **beh),
        types.FunctionDeclaration(
            name="save_visit",
            description="Save the visit ONLY after you read every field back and the ASHA clearly said yes "
                        "(haan / theek hai / aamaa). The server checks her actual words and refuses otherwise.",
            parameters=_obj({"confirmed": _s("BOOLEAN", "True only if the ASHA confirmed the read-back")},
                            ["confirmed"]), **beh),
        types.FunctionDeclaration(
            name="book_referral",
            description="Book a facility appointment for a saved visit with high or emergency risk flags.",
            parameters=_obj({
                "facility": _s("STRING", "Where to refer", enum=["PHC", "CHC", "District Hospital"]),
                "urgency": _s("STRING", "How soon", enum=["today", "within_24h", "routine"]),
                "reason": _s("STRING", "Short reason in English, from the risk flags"),
            }, ["facility", "urgency", "reason"]), **beh),
        types.FunctionDeclaration(
            name="request_transport",
            description="Request 102 ambulance transport. Use for emergency flags after the ASHA agrees.",
            parameters=_obj({"reason": _s("STRING", "Short reason in English")}, ["reason"]), **beh),
        types.FunctionDeclaration(
            name="notify_beneficiary",
            description="Send a templated SMS to the mother and schedule a follow-up call.",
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
        self.tap_confirmed_by: str | None = None  # set when the ASHA confirms an offline draft on screen

    # ------------------------------------------------------------ transcripts
    def on_user_text(self, text: str) -> None:
        self.user_text_since_update = (self.user_text_since_update + " " + text)[-400:]

    def user_confirmed(self) -> bool:
        t = self.user_text_since_update
        last_yes = max((m.end() for m in AFFIRM.finditer(t)), default=-1)
        last_no = max((m.end() for m in NEGATE.finditer(t)), default=-1)
        return last_yes > last_no and last_yes >= 0

    # ---------------------------------------------------------------- dispatch
    async def call(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = dict(args or {})
        key = hashlib.sha1(f"{name}:{json.dumps(args, sort_keys=True, default=str)}".encode()).hexdigest()
        now = time.monotonic()
        if key in self.recent_calls and now - self.recent_calls[key][0] < self.DEDUPE_WINDOW_S \
                and name != "get_beneficiary_history":
            return {**self.recent_calls[key][1], "deduplicated": True}
        handler = getattr(self, f"_t_{name}", None)
        if handler is None:
            result = {"ok": False, "error": f"unknown tool {name}"}
        else:
            try:
                result = await handler(**args)
            except TypeError as exc:
                result = {"ok": False, "error": f"bad arguments for {name}: {exc}"}
        if result.get("ok"):  # cache successes only, so a refused call can succeed once conditions change
            self.recent_calls[key] = (now, result)
        self.store.log("tool_call", visit_id=self.visit_id, tool=name, args=args, ok=result.get("ok", False))
        return result

    FOLLOW_UP_TOOLS = {"book_referral", "request_transport", "notify_beneficiary", "escalate_to_anm"}

    async def confirm_by_tap(self, by: str) -> dict[str, Any]:
        """Explicit on-screen confirmation of a draft the ASHA has reviewed (offline voice notes)."""
        self.tap_confirmed_by = by
        result = await self._t_save_visit(confirmed=True)
        if not result.get("ok"):
            self.tap_confirmed_by = None  # never leave a standing confirmation behind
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
            "beneficiary": {k: self.beneficiary[k] for k in ("id", "name", "mcp_card", "village")}
            if self.beneficiary else None,
            "draft": self.draft,
            "saved": self.saved_visit is not None,
            "confirmed_via": (self.saved_visit or {}).get("confirmed_via"),
            "bundle_id": (self.saved_visit or {}).get("bundle_id"),
            "incentive": (self.saved_visit or {}).get("incentive"),
            **assessed,
        }

    # ------------------------------------------------------------------ tools
    async def _t_get_beneficiary_history(self, query: str) -> dict[str, Any]:
        b = self.store.find_beneficiary(query)
        if not b:
            return {"ok": False, "error": f"No beneficiary found for '{query}'. Ask for the MCP card number."}
        self.beneficiary = b
        self.draft["beneficiary_id"] = b["id"]
        self.visit_type = "hbnc" if b["type"] == "newborn" else "anc"
        return {"ok": True, "beneficiary": {k: b.get(k) for k in ("id", "name", "mcp_card", "village", "age", "type")},
                "visit_type": self.visit_type, "previous_visits": b["visits"][:3]}

    async def _t_update_visit(self, **fields: Any) -> dict[str, Any]:
        if not self.beneficiary:
            return {"ok": False, "error": "Identify the beneficiary first with get_beneficiary_history."}
        if self.saved_visit:
            return {"ok": False, "error": "This visit is already saved. Start a new visit for changes."}
        if fields.get("visit_type"):
            self.visit_type = fields.pop("visit_type")
        changed = {k: v for k, v in fields.items() if v is not None}
        self.draft.update(changed)
        self.user_text_since_update = ""  # a new read-back and a new "haan" are needed after any change
        self.tap_confirmed_by = None
        st = self.state()
        if st["risk_level"] == "emergency" and not self.alerted_emergency:
            self.alerted_emergency = True
            reasons = "; ".join(f["message"] for f in st["risk_flags"] if f["severity"] == "emergency")
            self.store.add_alert(self.beneficiary, "emergency", reasons, self.asha_id)
        self.store.publish("draft", {"visit": st})
        guidance = ("Read back all fields and ask for confirmation." if st["complete"]
                    else f"Ask only for: {', '.join(st['missing_fields'] + st['issues'])}.")
        if st["risk_level"] == "emergency":
            guidance = ("EMERGENCY signs present. The ANM has been alerted. Tell the ASHA calmly to arrange urgent "
                        "care now and ask 'Kya main 102 ambulance bulaun?'. When she says yes, CALL request_transport "
                        "immediately. Do not say the ambulance is on its way until request_transport returns ok. "
                        + guidance)
        return {"ok": True, "updated": list(changed), **st, "next_step": guidance}

    async def _t_save_visit(self, confirmed: bool = False) -> dict[str, Any]:
        if self.saved_visit:
            return {"ok": True, "already_saved": True, "visit": self.saved_visit}
        st = self.state()
        if not self.beneficiary or not st["complete"]:
            return {"ok": False, "error": "Visit is incomplete", "missing_fields": st["missing_fields"],
                    "issues": st["issues"]}
        if not confirmed or not (self.user_confirmed() or self.tap_confirmed_by):
            return {"ok": False, "error": "Not saved: the ASHA has not confirmed the read-back in her own words. "
                                          "Read the fields back and wait for haan / theek hai."}
        bundle = fhir.build_visit_bundle(self.beneficiary, self.draft, self.visit_type, st["risk_flags"],
                                         self.asha_id)
        refs = await self.store.fhir.transaction(bundle)
        encounter_id = next(r.split("/")[1] for r in refs if r.startswith("Encounter/"))
        visit = {"id": self.visit_id, "visit_type": self.visit_type, "beneficiary_id": self.beneficiary["id"],
                 "name": self.beneficiary["name"], "village": self.beneficiary.get("village"),
                 "slots": dict(self.draft), "risk_level": st["risk_level"], "risk_flags": st["risk_flags"],
                 "bundle_id": bundle["id"], "encounter_id": encounter_id, "saved_at": fhir.now_iso(),
                 "asha_id": self.asha_id, "cost_rs": round(self.cost_rs, 2), "actions": [],
                 "confirmed_via": "screen tap (offline note)" if self.tap_confirmed_by else "voice"}
        self.saved_visit = visit
        self.store.visits.append(visit)
        self.beneficiary["visits"].insert(0, {"date": visit["saved_at"][:10], "visit_type": self.visit_type,
                                              **{k: v for k, v in self.draft.items() if k != "beneficiary_id"}})
        registers = self.store.fan_out_registers(self.beneficiary, visit)
        incentive = self.store.add_incentive(self.asha_id, visit)
        visit["incentive"] = {"id": incentive["id"], "amount_rs": incentive["amount_rs"]}
        visit["actions"] += [f"FHIR bundle saved ({len(refs)} resources)",
                             *[f"Queued to {r['target']}" for r in registers],
                             f"Incentive logged: Rs {incentive['amount_rs']}"]
        if st["risk_level"] in ("high", "emergency"):
            self.store.add_alert(self.beneficiary, st["risk_level"],
                                 "; ".join(f["message"] for f in st["risk_flags"]), self.asha_id)
        self.store.log("visit_saved", visit_id=self.visit_id, beneficiary_id=self.beneficiary["id"],
                       risk=st["risk_level"], bundle_id=bundle["id"],
                       confirmation=(f"tap by {self.tap_confirmed_by}" if self.tap_confirmed_by
                                     else self.user_text_since_update[-80:]))
        self.store.publish("visit_saved", {"visit": visit})
        nxt = ("High-risk: book a referral now, then send the SMS." if st["risk_level"] in ("high", "emergency")
               else "Tell the ASHA the visit is saved. Offer an ANC reminder SMS.")
        return {"ok": True, "saved": True, "fhir_resources": len(refs), "risk_level": st["risk_level"],
                "risk_flags": st["risk_flags"], "next_step": nxt}

    def _require_saved(self) -> dict[str, Any] | None:
        if not self.saved_visit:
            return {"ok": False, "error": "Save the visit first (read back and get confirmation)."}
        return None

    async def _t_book_referral(self, facility: str, urgency: str, reason: str) -> dict[str, Any]:
        if (err := self._require_saved()):
            return err
        appt = fhir.build_appointment(self.beneficiary["id"], self.saved_visit["encounter_id"], facility, urgency,
                                      reason)
        ref = await self.store.fhir.create(appt)
        self.saved_visit["referral"] = {"facility": facility, "start": appt["start"], "urgency": urgency}
        self.saved_visit["actions"].append(f"Referral booked: {facility}, {appt['start'][:16].replace('T', ' ')}")
        self.store.publish("action", {"visit_id": self.visit_id, "action": "referral", "ref": ref})
        return {"ok": True, "appointment": ref, "facility": facility, "start": appt["start"]}

    async def _t_request_transport(self, reason: str) -> dict[str, Any]:
        if not self.beneficiary:
            return {"ok": False, "error": "Identify the beneficiary first."}
        if self.state()["risk_level"] not in ("high", "emergency"):
            return {"ok": False, "error": "Transport is only requested for high-risk or emergency flags."}
        sr = fhir.build_transport_request(self.beneficiary["id"], reason)
        ref = await self.store.fhir.create(sr)
        item = self.store.dispatch_102(self.beneficiary, reason)
        if self.saved_visit:
            self.saved_visit["actions"].append("102 transport requested")
        self.store.publish("action", {"visit_id": self.visit_id, "action": "transport", "ref": ref})
        return {"ok": True, "service_request": ref, "dispatch_id": item["id"], "pickup": item["pickup"]}

    async def _t_notify_beneficiary(self, message_type: str, language: str | None = None) -> dict[str, Any]:
        if (err := self._require_saved()):
            return err
        lang = language or self.beneficiary.get("language", "hi")
        ref = self.saved_visit.get("referral") or {}
        when = "jald"
        if ref.get("start"):
            when = datetime.fromisoformat(ref["start"]).strftime("%d %b, %I:%M %p")
        template = SMS_TEMPLATES.get((message_type, lang)) or SMS_TEMPLATES[(message_type, "en")]
        text = template.format(name=self.beneficiary["name"].split()[0], facility=ref.get("facility", "PHC"),
                               when=when)
        sms = self.store.send_sms(self.beneficiary, text)
        follow = self.store.schedule_followup(self.beneficiary, 48, f"Check {message_type} outcome")
        await self.store.fhir.create(fhir.build_communication(self.beneficiary["id"], text, lang))
        self.saved_visit["actions"] += ["SMS sent to mother", "Follow-up call in 48 h"]
        self.store.publish("action", {"visit_id": self.visit_id, "action": "sms"})
        return {"ok": True, "sms_id": sms["id"], "followup_due": follow["due"]}

    async def _t_escalate_to_anm(self, reason: str) -> dict[str, Any]:
        if not self.beneficiary:
            return {"ok": False, "error": "Identify the beneficiary first."}
        alert = self.store.add_alert(self.beneficiary, self.state()["risk_level"], reason, self.asha_id)
        return {"ok": True, "alert_id": alert["id"]}
