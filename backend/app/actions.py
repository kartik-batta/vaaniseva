"""Explicitly authorized synthetic test actions; never deliver patient information.

The durable outbox is the source of truth. Network calls happen outside CAS.
Unknown submission outcomes are held for manual investigation, never replayed.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

from .fhir import new_id, now_iso
from .persistence import PersistenceError

PHONE = re.compile(r"\+[1-9]\d{7,14}")
SID = re.compile(r"SM[a-fA-F0-9]{32}")
ACCOUNT = re.compile(r"AC[a-fA-F0-9]{32}")
STATES = {"proposed": {"authorized"}, "authorized": {"queued"}, "queued": {"confirmed", "failed"},
          "confirmed": set(), "failed": set()}
OUTCOMES = {"contacted", "not_reached", "reported_attended", "reported_not_attended", "needs_review"}


class ActionError(PersistenceError):
    pass


def require(ok, message):
    if not ok:
        raise ActionError(message)


def transition(item, target):
    require(target in STATES.get(item["phase"], set()), "Invalid action transition")
    item["phase"] = target
    item["updated_at"] = now_iso()


def facility_availability(facility):
    # Fixed synthetic fixture; not actual availability and not a booking.
    require(facility in {"PHC", "CHC", "District Hospital"}, "Unknown test facility")
    return {"facility": facility, "source": "synthetic-facility-fixture-v1",
            "availability": {"PHC": "test_slot_available", "CHC": "test_slot_unavailable",
                             "District Hospital": "unknown"}[facility],
            "simulated": True, "booking_confirmed": False}


def test_message(action_id):
    return "VaaniSeva synthetic connectivity test. No patient information. Ref " + action_id


class TwilioGateway:
    """Dedicated live test recipient; test credentials do not prove delivery."""
    def __init__(self, account, token, sender, recipient):
        require(bool(ACCOUNT.fullmatch(account or "")) and bool(token)
                and bool(PHONE.fullmatch(sender or "")) and bool(PHONE.fullmatch(recipient or ""))
                and sender != recipient, "Configure dedicated test SMS account, sender and recipient")
        from .store import SEED_BENEFICIARIES
        require(recipient not in {re.sub(r'[^+0-9]', '', b['phone']) for b in SEED_BENEFICIARIES},
                'Synthetic seed phone numbers are forbidden as test recipients')
        self.account, self.token, self.sender, self.recipient = account, token, sender, recipient
        self.destination = hashlib.sha256(f"{account}:{sender}:{recipient}".encode()).hexdigest()
        self.url = f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages"

    @property
    def masked_recipient(self):
        return "••••" + self.recipient[-4:]

    async def request(self, method, url, data=None):
        import httpx
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                response = await client.request(method, url, data=data, auth=(self.account, self.token))
            if not 200 <= response.status_code < 300:
                raise ActionError(f"SMS gateway HTTP {response.status_code}; outcome unverified")
            result = response.json()
            require(isinstance(result, dict), "Invalid gateway response")
            return result
        except ActionError:
            raise
        except Exception as exc:
            raise ActionError("SMS gateway unavailable; outcome unverified") from exc

    def check(self, response, action_id, sid=None):
        require(bool(SID.fullmatch(str(response.get("sid", "")))) and (sid is None or response["sid"] == sid)
                and response.get("account_sid") == self.account
                and response.get("to") == self.recipient and response.get("from") == self.sender
                and response.get("body") == test_message(action_id),
                "Gateway receipt does not match authorized test message")
        status = response.get("status")
        require(status in {"accepted", "queued", "sending", "sent", "delivered", "failed", "undelivered", "canceled"},
                "Unrecognized gateway status")
        return {"sid": response["sid"], "provider_status": status}

    async def submit(self, action_id):
        response = await self.request("POST", self.url + ".json",
                                      {"To": self.recipient, "From": self.sender, "Body": test_message(action_id)})
        return self.check(response, action_id)

    async def fetch(self, action_id, sid):
        require(bool(SID.fullmatch(sid)), "Invalid receipt identifier")
        response = await self.request("GET", self.url + "/" + sid + ".json")
        return self.check(response, action_id, sid)


def find_action(store, action_id):
    item = store.external_actions.get(action_id)
    require(item is not None, "Unknown action")
    return item


def saved_source(store, sms_id):
    sms = next((o for o in store.outbox if o["id"] == sms_id and o["channel"] == "sms"), None)
    require(sms and sms.get("simulated") is True, "Only a scoped simulated SMS may be tested")
    visit = next((v for v in store.visits if v["id"] == sms.get("visit_id")), None)
    require(visit and visit.get("confirmed_revision") and visit["beneficiary_id"] == sms["beneficiary_id"]
            and visit["confirmed_revision"] == sms.get("revision") and visit["asha_id"] == sms.get("asha_id"),
            "Committed source revision and owner required")
    return visit


def propose(store, sms_id, gateway):
    require(store.repository is not None, "Durable state required")
    visit = saved_source(store, sms_id)
    existing = next((a for a in store.external_actions.values() if a["source_sms_id"] == sms_id), None)
    if existing:
        return existing
    item = {"id": new_id(), "source_sms_id": sms_id, "visit_id": visit["id"],
            "revision": visit["confirmed_revision"], "asha_id": visit["asha_id"],
            "kind": "test_sms", "phase": "proposed", "destination": gateway.destination,
            "masked_recipient": gateway.masked_recipient, "at": now_iso(),
            "provider_status": None, "sid": None, "submission_attempted": False,
            "checks": 0, "delivery_evidence": None}
    store.external_actions[item["id"]] = item
    store.log("test_sms_proposed", action_id=item["id"], visit_id=item["visit_id"])
    return item


def authorize(store, action_id, revision, consent, gateway, actor):
    item = find_action(store, action_id)
    visit = saved_source(store, item["source_sms_id"])
    require(consent is True and revision == item["revision"] == visit["confirmed_revision"]
            and gateway.destination == item["destination"], "Explicit consent, source revision and destination must match")
    if item["phase"] != "proposed":
        require(item.get("authorization") is not None, "Missing authorization")
        return item
    transition(item, "authorized")
    item["authorization"] = {"by": actor, "at": now_iso(), "revision": revision,
                              "destination": item["destination"], "test_recipient_consent_attested": True,
                              "expires_at": (datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()}
    store.log("test_sms_authorized", action_id=action_id, revision=revision, by=actor)
    return item


def verify_bound(store, item, gateway):
    visit = saved_source(store, item["source_sms_id"])
    auth = item.get("authorization") or {}
    require(item["destination"] == gateway.destination == auth.get("destination") and
            item["revision"] == visit["confirmed_revision"] == auth.get("revision") and
            auth.get("test_recipient_consent_attested") is True, "Authorization or configuration changed")


async def process(store, action_id, gateway):
    item = find_action(store, action_id)
    verify_bound(store, item, gateway)
    if item["phase"] in {"confirmed", "failed"}:
        return item
    if item["phase"] == "authorized":
        require(datetime.fromisoformat(item["authorization"]["expires_at"]) > datetime.now(timezone.utc),
                "Authorization expired; do not submit")
        with store.atomic():
            transition(item, "queued")
            item["submission_attempted"] = True
            item["provider_status"] = "submission_pending"
            store.log("test_sms_submission_started", action_id=action_id)
        # Exactly one attempt at POST. A crash before or after POST is deliberately
        # indistinguishable; no blind retry, even if the provider returned an error.
        try:
            result = await gateway.submit(action_id)
        except ActionError:
            with store.atomic():
                item["provider_status"] = "submission_unknown"
                store.log("test_sms_submission_unverified", action_id=action_id)
            return item
        with store.atomic():
            item["sid"] = result["sid"]
            item["provider_status"] = result["provider_status"]
            # POST alone never establishes confirmed delivery.
            if result["provider_status"] in {"failed", "undelivered", "canceled"}:
                transition(item, "failed")
            store.log("test_sms_submission_receipt", action_id=action_id, sid=item["sid"],
                      provider_status=item["provider_status"])
        return item
    require(item["phase"] == "queued", "Authorize the proposed action first")
    if not item.get("sid"):
        return item  # uncertain outcome: investigate provider logs; never resubmit
    require(item["checks"] < 20, "Receipt check limit reached; review provider logs")
    if item.get("next_check_at"):
        require(datetime.fromisoformat(item["next_check_at"]) <= datetime.now(timezone.utc), "Wait until next receipt check")
    with store.atomic():
        item["checks"] += 1
        item["next_check_at"] = (datetime.now(timezone.utc) + timedelta(seconds=min(300, 2**min(item["checks"], 8)))).isoformat()
    try:
        result = await gateway.fetch(action_id, item["sid"])
    except ActionError:
        with store.atomic():
            store.log("test_sms_receipt_unavailable", action_id=action_id)
        return item
    with store.atomic():
        item["provider_status"] = result["provider_status"]
        if result["provider_status"] == "delivered":
            transition(item, "confirmed")
            item["delivery_evidence"] = {"source": "authenticated_message_get", "sid": item["sid"], "at": now_iso()}
        elif result["provider_status"] in {"failed", "undelivered", "canceled"}:
            transition(item, "failed")
        store.log("test_sms_receipt_checked", action_id=action_id, provider_status=item["provider_status"])
    return item


def record_followup(store, action_id, outcome, actor):
    require(outcome in OUTCOMES, "Unknown follow-up outcome")
    row = next((o for o in store.outbox if o["id"] == action_id and o["channel"] == "voice_followup"), None)
    require(row and row.get("simulated") is True and row.get("visit_id"), "Unknown scoped follow-up")
    visit = next((v for v in store.visits if v["id"] == row["visit_id"]), None)
    require(visit and visit["beneficiary_id"] == row["beneficiary_id"] and
            visit["asha_id"] == row["asha_id"] and visit["confirmed_revision"] == row["revision"], "Follow-up source mismatch")
    if row.get("outcome"):
        require(row["outcome"]["value"] == outcome, "Outcome already recorded; supervisor amendment required")
        return row
    row["outcome"] = {"value": outcome, "by": actor, "at": now_iso(), "source": "manual_demo_report",
                      "verified": False}
    row["status"] = "outcome recorded (mock)"
    store.log("followup_outcome_recorded", action_id=action_id, visit_id=visit["id"], by=actor, outcome=outcome)
    return row


def public_view(item):
    """Do not expose credentials, full destination or authorization configuration."""
    return {k: item.get(k) for k in ("id", "source_sms_id", "visit_id", "revision", "kind", "phase",
             "masked_recipient", "provider_status", "sid", "checks", "next_check_at",
             "delivery_evidence", "at", "updated_at")}


