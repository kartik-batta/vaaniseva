"""In-memory store with JSON persistence, mock government adapters and an event bus.

Everything here is synthetic. Local FHIR is authoritative for workflow commits;
cloud_fhir publishes a separate verified transaction after the durable commit.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
from collections import deque
from contextlib import contextmanager
from .persistence import PersistenceError, encode, decode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .fhir import new_id, now_iso

SEED_BENEFICIARIES: list[dict[str, Any]] = [
    {"id": "ben-4471", "name": "Priya Devi", "aliases": ["प्रिया देवी", "प्रिया", "பிரியா"], "mcp_card": "4471", "village": "Rampur", "age": 24,
     "type": "pregnant", "lmp_weeks_at_registration": 8, "phone": "+91-90000-04471", "language": "hi",
     "visits": [
         {"date": "2026-11-05", "visit_type": "anc", "gestational_weeks": 24, "bp_systolic": 124, "bp_diastolic": 80,
          "hb_g_dl": 9.8, "weight_kg": 54, "oedema": False},
         {"date": "2026-10-06", "visit_type": "anc", "gestational_weeks": 20, "bp_systolic": 118, "bp_diastolic": 76,
          "hb_g_dl": 10.2, "weight_kg": 52, "oedema": False},
     ]},
    {"id": "ben-3820", "name": "Rekha Kumari", "aliases": ["रेखा कुमारी", "रेखा", "ரேகா"], "mcp_card": "3820", "village": "Rampur", "age": 29,
     "type": "pregnant", "phone": "+91-90000-03820", "language": "hi",
     "visits": [{"date": "2026-11-20", "visit_type": "anc", "gestational_weeks": 32, "bp_systolic": 130,
                 "bp_diastolic": 84, "hb_g_dl": 7.4, "weight_kg": 58, "oedema": False}]},
    {"id": "ben-5102", "name": "Meena Kumari", "aliases": ["मीना कुमारी", "मीना", "மீனா"], "mcp_card": "5102", "village": "Sonpur", "age": 21,
     "type": "pregnant", "phone": "+91-90000-05102", "language": "hi", "visits": []},
    {"id": "ben-7730", "name": "Lakshmi (baby of)", "aliases": ["லட்சுமி", "லக்ஷ்மி", "लक्ष्मी", "laxmi"],
     "mcp_card": "7730", "village": "Thiruvallur", "age": 0,
     "type": "newborn", "mother": "Lakshmi S", "phone": "+91-90000-07730", "language": "ta",
     "visits": [{"date": "2026-11-30", "visit_type": "hbnc", "newborn_age_days": 3, "newborn_weight_g": 2600,
                 "temperature_c": 36.8, "breastfeeding_ok": True}]},
]

INCENTIVE_RS = {"anc": 300, "hbnc": 250}  # illustrative ledger amounts, not official rates


class LocalFhirStore:
    """Very small FHIR-ish resource store (create/read/search by type)."""

    def __init__(self) -> None:
        self.resources: dict[str, dict[str, dict[str, Any]]] = {}

    async def transaction(self, bundle: dict[str, Any]) -> list[str]:
        refs = []
        for entry in bundle["entry"]:
            r = entry["resource"]
            self.resources.setdefault(r["resourceType"], {})[r["id"]] = r
            refs.append(f"{r['resourceType']}/{r['id']}")
        self.resources.setdefault("Bundle", {})[bundle["id"]] = bundle
        return refs

    async def create(self, resource: dict[str, Any]) -> str:
        self.resources.setdefault(resource["resourceType"], {})[resource["id"]] = resource
        return f"{resource['resourceType']}/{resource['id']}"

    def search(self, rtype: str, patient_id: str | None = None) -> list[dict[str, Any]]:
        out = list(self.resources.get(rtype, {}).values())
        if patient_id:
            def references_patient(node):
                if isinstance(node, dict):
                    return node.get('reference') == f'Patient/{patient_id}' or any(references_patient(v) for v in node.values())
                if isinstance(node, list):
                    return any(references_patient(v) for v in node)
                return False
            out = [r for r in out if references_patient(r)]
        return out

    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in self.resources.items()}



class Store:
    def __init__(self, data_dir: Path, fhir_store: LocalFhirStore | None = None) -> None:
        self.data_dir = data_dir
        self.fhir = fhir_store or LocalFhirStore()
        self.lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue] = set()
        self.repository = None
        self.version = -1
        self.unavailable = False
        self._pending_events = None
        self.reset()

    def snapshot(self):
        return {k: getattr(self, k) for k in ("beneficiaries", "visits", "outbox", "alerts", "incentives", "audit")} | {
            "fhir_resources": self.fhir.resources, "turn_metrics": list(self.turn_metrics),
            "fhir_publications": self.fhir_publications, "external_actions": self.external_actions}

    def restore(self, data):
        for key in ("beneficiaries", "visits", "outbox", "alerts", "incentives", "audit"):
            setattr(self, key, data[key])
        self.fhir.resources = data["fhir_resources"]
        self.fhir_publications = data.get("fhir_publications", {})
        self.external_actions = data.get("external_actions", {})
        self.turn_metrics = deque(data["turn_metrics"], maxlen=2000)

    def bind(self, repository, workspace_id, snapshot, restore):
        if type(self.fhir) is not LocalFhirStore:
            raise PersistenceError("Atomic local snapshots cannot include external FHIR writes")
        self.repository, self.workspace_id = repository, workspace_id
        self.snapshot_workspace, self.restore_workspace = snapshot, restore

    @contextmanager
    def atomic(self):
        """One complete local mutation plus FHIR/mock effects, acknowledged after CAS.

        Durable operations must not await external I/O or suspend in this context.
        The current local FHIR methods complete without suspension; cloud FHIR is refused.
        """
        if not self.repository:
            yield
            return
        if self.unavailable:
            raise PersistenceError("Workspace unavailable; reconnect before retrying")
        if self._pending_events is not None:
            raise PersistenceError("Nested durable operation not supported")
        before = encode(self.snapshot_workspace())
        self._pending_events = []
        try:
            yield
        except BaseException:
            self.restore_workspace(decode(before))
            self._pending_events = None
            raise
        try:
            after = encode(self.snapshot_workspace())
            if after != before or self.version == -1:
                record = self.repository.compare_and_swap(self.workspace_id, self.version, after)
                self.version = record.version
            else:
                record = self.repository.load(self.workspace_id)
                if not record or record.version != self.version:
                    from .persistence import Conflict
                    raise Conflict("Workspace changed; reopen before retrying")
        except BaseException:
            self.unavailable = True
            self._pending_events = None
            self.restore_workspace(decode(before))
            raise
        events, self._pending_events = self._pending_events, None
        for kind, payload in events:
            self.publish(kind, payload)

    # ----------------------------------------------------------------- state
    def reset(self) -> None:
        self.beneficiaries = {b["id"]: copy.deepcopy(b) for b in SEED_BENEFICIARIES}
        self.visits: list[dict[str, Any]] = []
        self.outbox: list[dict[str, Any]] = []      # SMS, 102, register fan-out (mock adapters)
        self.alerts: list[dict[str, Any]] = []      # ANM supervisor alerts
        self.incentives: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.fhir_publications: dict[str, dict[str, Any]] = {}
        self.external_actions: dict[str, dict[str, Any]] = {}
        self.turn_metrics: deque[dict[str, Any]] = deque(maxlen=2000)
        if isinstance(self.fhir, LocalFhirStore):
            self.fhir.resources = {}

    def find_beneficiary(self, query: str) -> dict[str, Any] | None:
        """Match by MCP card number (any digit run, any script's digits) or by name / alias in any script."""
        q = (query or "").strip().lower()
        if not q:
            return None
        numbers = {str(int(run)) for run in re.findall(r"\d+", q)}  # int() also reads Devanagari/Tamil digits
        for b in self.beneficiaries.values():
            if b["mcp_card"] in numbers:
                return b
        for b in self.beneficiaries.values():
            names = [b["name"].lower(), b["name"].lower().split()[0], *[a.lower() for a in b.get("aliases", [])]]
            if any(n in q or (len(q) >= 3 and q in n) for n in names if len(n) >= 3):
                return b
        return None

    # ----------------------------------------------------------------- events
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        if self._pending_events is not None:
            self._pending_events.append((kind, copy.deepcopy(payload)))
            return
        event = {"kind": kind, "at": now_iso(), **payload}
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def log(self, action: str, **details: Any) -> None:
        entry = {"id": new_id(), "at": now_iso(), "action": action, **details}
        self.audit.append(entry)
        self._append_jsonl("audit.jsonl", entry)

    def record_metric(self, metric: dict[str, Any]) -> None:
        metric = {"at": now_iso(), **metric}
        self.turn_metrics.append(metric)
        self._append_jsonl("metrics.jsonl", metric)
        self.publish("metric", {"metric": metric})

    def _append_jsonl(self, name: str, obj: dict[str, Any]) -> None:
        if self.repository:
            return  # authoritative audit is in the atomic snapshot, not an ephemeral side file
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            with open(self.data_dir / name, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
        except OSError:
            pass

    # ------------------------------------------------------- mock adapters
    def fan_out_registers(self, beneficiary: dict[str, Any], visit: dict[str, Any]) -> list[dict[str, Any]]:
        """Mock RCH/ANMOL, U-WIN and Ni-kshay writes with the shape of a real payload."""
        targets = ["RCH/ANMOL"] if visit["visit_type"] == "anc" else ["RCH/ANMOL", "U-WIN"]
        out = []
        for t in targets:
            item = {"id": new_id(), "channel": "register", "target": t, "status": "queued",
                    "beneficiary_id": beneficiary["id"], "payload_ref": visit["bundle_id"], "at": now_iso(),
                    "simulated": True, "visit_id": visit["id"], "revision": visit["confirmed_revision"], "asha_id": visit["asha_id"]}
            self.outbox.append(item)
            out.append(item)
        return out

    def send_sms(self, beneficiary: dict[str, Any], text: str, visit: dict[str, Any]) -> dict[str, Any]:
        item = {"id": new_id(), "channel": "sms", "text": text, "simulated": True,
                "visit_id": visit["id"], "revision": visit["confirmed_revision"], "asha_id": visit["asha_id"],
                "beneficiary_id": beneficiary["id"], "status": "queued (mock)", "at": now_iso()}
        self.outbox.append(item)
        return item

    def schedule_followup(self, beneficiary: dict[str, Any], hours: int, purpose: str, visit: dict[str, Any]) -> dict[str, Any]:
        due = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="minutes")
        item = {"id": new_id(), "channel": "voice_followup", "beneficiary_id": beneficiary["id"],
                "due": due, "purpose": purpose, "status": "scheduled (mock)", "at": now_iso(),
                "simulated": True, "visit_id": visit["id"], "revision": visit["confirmed_revision"], "asha_id": visit["asha_id"]}
        self.outbox.append(item)
        return item

    def dispatch_102(self, beneficiary: dict[str, Any], reason: str, visit_id: str, revision: str, asha_id: str) -> dict[str, Any]:
        item = {"id": new_id(), "channel": "102", "beneficiary_id": beneficiary["id"],
                "pickup": beneficiary.get("village"), "reason": reason, "status": "requested (mock)",
                "at": now_iso(), "simulated": True, "visit_id": visit_id, "revision": revision, "asha_id": asha_id}
        self.outbox.append(item)
        return item

    def add_alert(self, beneficiary: dict[str, Any], severity: str, reason: str, asha_id: str, key: str | None = None) -> dict[str, Any]:
        if key:
            existing = next((a for a in self.alerts if a.get("idempotency_key") == key), None)
            if existing:
                return existing
        item = {"id": new_id(), "beneficiary_id": beneficiary["id"], "name": beneficiary["name"],
                "severity": severity, "reason": reason, "asha_id": asha_id, "at": now_iso(), "status": "open"}
        if key:
            item["idempotency_key"] = key
        self.alerts.append(item)
        self.publish("alert", {"alert": item})
        return item

    def ack_alert(self, alert_id: str, by: str) -> dict[str, Any] | None:
        for a in self.alerts:
            if a["id"] == alert_id:
                if a["status"] == "acknowledged":
                    return a
                a.update(status="acknowledged", acked_by=by, acked_at=now_iso())
                self.log("alert_acknowledged", alert_id=alert_id, by=by)
                self.publish("alert", {"alert": a})
                return a
        return None

    def add_incentive(self, asha_id: str, visit: dict[str, Any]) -> dict[str, Any]:
        if not any(v is visit for v in self.visits) or not visit.get("confirmed_revision") or visit.get("asha_id") != asha_id or visit.get("visit_type") not in INCENTIVE_RS:
            raise ValueError("Incentive requires eligible committed visit and matching owner")
        existing = [i for i in self.incentives if i["visit_id"] == visit["id"]]
        if existing:
            if len(existing) != 1 or existing[0]["asha_id"] != asha_id or existing[0]["visit_type"] != visit["visit_type"] or existing[0]["amount_rs"] != INCENTIVE_RS[visit["visit_type"]]:
                raise ValueError("Incentive ledger conflict")
            return existing[0]
        item = {"id": new_id(), "asha_id": asha_id, "visit_id": visit["id"], "visit_type": visit["visit_type"],
                "revision": visit["confirmed_revision"], "amount_rs": INCENTIVE_RS[visit["visit_type"]],
                "status": "illustrative (mock)", "simulated": True, "at": now_iso()}
        self.incentives.append(item)
        return item

    # ------------------------------------------------------------- dashboard
    def dashboard(self) -> dict[str, Any]:
        order = {"emergency": 0, "high": 1, "moderate": 2, "none": 3}
        queue = sorted([v for v in self.visits if v["risk_level"] in ("emergency", "high", "moderate")],
                       key=lambda v: (order[v["risk_level"]], v["saved_at"]))
        lat = sorted(m["ttfa_ms"] for m in self.turn_metrics if m.get("ttfa_ms") is not None)
        costs = [v.get("cost_rs", 0.0) for v in self.visits]

        def pct(p: float) -> float | None:
            if not lat:
                return None
            return lat[min(len(lat) - 1, int(round(p * (len(lat) - 1))))]

        return {
            "visits_today": len(self.visits),
            "high_risk_queue": queue,
            "alerts": list(reversed(self.alerts))[:20],
            "outbox": list(reversed(self.outbox))[:30],
            "incentives_rs": sum(i["amount_rs"] for i in self.incentives),
            "latency": {"p50_ms": pct(0.5), "p90_ms": pct(0.9), "turns": len(lat)},
            "avg_cost_rs": round(sum(costs) / len(costs), 2) if costs else None,
            "fhir_counts": self.fhir.counts(),
        }
