"""FHIR R4 resource builders, shaped after the ABDM / NRCeS profiles.

The prototype is *aligned with* the NRCeS implementation guide
(https://www.nrces.in/ndhm/fhir/r4/) but not certified against it.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any

NRCES = "https://nrces.in/ndhm/fhir/r4/StructureDefinition/"
LOINC = "http://loinc.org"
SNOMED = "http://snomed.info/sct"
LOCAL_TZ = ZoneInfo(os.getenv("APP_TIMEZONE", "Asia/Kolkata"))

LOINC_CODES = {
    "gestational_weeks": ("49051-6", "Gestational age in weeks", "wk"),
    "hb_g_dl": ("718-7", "Hemoglobin [Mass/volume] in Blood", "g/dL"),
    "weight_kg": ("29463-7", "Body weight", "kg"),
    "newborn_weight_g": ("29463-7", "Body weight", "g"),
    "temperature_c": ("8310-5", "Body temperature", "Cel"),
    "resp_rate": ("9279-1", "Respiratory rate", "/min"),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return str(uuid.uuid4())


def _ref(rtype: str, rid: str) -> dict[str, str]:
    return {"reference": f"{rtype}/{rid}"}


def _observation(patient_id: str, encounter_id: str, key: str, value: float, when: str) -> dict[str, Any]:
    code, display, unit = LOINC_CODES[key]
    return {
        "resourceType": "Observation",
        "id": new_id(),
        "meta": {"profile": [NRCES + "Observation"]},
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": code, "display": display}], "text": display},
        "subject": _ref("Patient", patient_id),
        "encounter": _ref("Encounter", encounter_id),
        "effectiveDateTime": when,
        "valueQuantity": {"value": value, "unit": unit, "system": "http://unitsofmeasure.org", "code": unit},
    }


def build_visit_bundle(beneficiary: dict[str, Any], slots: dict[str, Any], visit_type: str,
                       flags: list[dict[str, Any]], asha_id: str) -> dict[str, Any]:
    """Return a FHIR transaction Bundle for one ANC or HBNC home visit."""
    when = now_iso()
    pid = beneficiary["id"]
    enc_id = new_id()
    entries: list[dict[str, Any]] = []

    encounter = {
        "resourceType": "Encounter",
        "id": enc_id,
        "meta": {"profile": [NRCES + "Encounter"]},
        "status": "finished",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "HH", "display": "home health"},
        "type": [{"text": "Antenatal home visit" if visit_type == "anc" else "Home-based newborn care visit"}],
        "subject": _ref("Patient", pid),
        "participant": [{"individual": {"reference": f"Practitioner/{asha_id}", "display": "ASHA"}}],
        "period": {"start": when, "end": when},
    }
    entries.append(encounter)

    if slots.get("bp_systolic") is not None and slots.get("bp_diastolic") is not None:
        entries.append({
            "resourceType": "Observation",
            "id": new_id(),
            "meta": {"profile": [NRCES + "Observation"]},
            "status": "final",
            "code": {"coding": [{"system": LOINC, "code": "85354-9", "display": "Blood pressure panel"}],
                     "text": "Blood pressure"},
            "subject": _ref("Patient", pid),
            "encounter": _ref("Encounter", enc_id),
            "effectiveDateTime": when,
            "component": [
                {"code": {"coding": [{"system": LOINC, "code": "8480-6", "display": "Systolic blood pressure"}]},
                 "valueQuantity": {"value": float(slots["bp_systolic"]), "unit": "mm[Hg]"}},
                {"code": {"coding": [{"system": LOINC, "code": "8462-4", "display": "Diastolic blood pressure"}]},
                 "valueQuantity": {"value": float(slots["bp_diastolic"]), "unit": "mm[Hg]"}},
            ],
        })
    for key in LOINC_CODES:
        if slots.get(key) is not None and not (visit_type == "hbnc" and key == "weight_kg"):
            entries.append(_observation(pid, enc_id, key, float(slots[key]), when))
    if slots.get("oedema") is not None:
        entries.append({
            "resourceType": "Observation", "id": new_id(), "meta": {"profile": [NRCES + "Observation"]},
            "status": "final",
            "code": {"coding": [{"system": SNOMED, "code": "267038008", "display": "Edema"}], "text": "Oedema"},
            "subject": _ref("Patient", pid), "encounter": _ref("Encounter", enc_id), "effectiveDateTime": when,
            "valueBoolean": bool(slots["oedema"]),
        })
    for flag in flags:
        entries.append({
            "resourceType": "Condition", "id": new_id(), "meta": {"profile": [NRCES + "Condition"]},
            "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                                           "code": "active"}]},
            "verificationStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                                               "code": "provisional"}]},
            "category": [{"text": "Screening flag (rules engine, needs medical officer review)"}],
            "severity": {"text": flag["severity"]},
            "code": {"text": flag["message"]},
            "subject": _ref("Patient", pid), "encounter": _ref("Encounter", enc_id), "recordedDate": when,
            "note": [{"text": f"Prototype screening rule ({flag.get('ruleset_version', 'unversioned')}): {flag['basis']}; clinician review pending"}],
        })

    return {
        "resourceType": "Bundle",
        "id": new_id(),
        "type": "transaction",
        "timestamp": when,
        "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r,
                   "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}} for r in entries],
    }


def build_appointment(patient_id: str, encounter_id: str, facility: str, urgency: str, reason: str) -> dict[str, Any]:
    start = datetime.now(LOCAL_TZ) + (timedelta(hours=2) if urgency == "today" else
                                          timedelta(hours=20) if urgency == "within_24h" else timedelta(days=7))
    start = start.replace(minute=30 if start.minute >= 30 else 0, second=0, microsecond=0)
    return {
        "resourceType": "Appointment", "id": new_id(), "meta": {"profile": [NRCES + "Appointment"]},
        "status": "proposed",
        "serviceType": [{"text": "Antenatal / newborn referral"}],
        "reasonCode": [{"text": reason}],
        "priority": 1 if urgency == "today" else 3 if urgency == "within_24h" else 5,
        "start": start.isoformat(timespec="minutes"),
        "end": (start + timedelta(minutes=30)).isoformat(timespec="minutes"),
        "supportingInformation": [_ref("Encounter", encounter_id)],
        "participant": [
            {"actor": {"reference": f"Patient/{patient_id}"}, "status": "accepted"},
            {"actor": {"display": facility}, "status": "accepted"},
        ],
    }


def build_transport_request(patient_id: str, reason: str) -> dict[str, Any]:
    return {
        "resourceType": "ServiceRequest", "id": new_id(), "meta": {"profile": [NRCES + "ServiceRequest"]},
        "status": "draft", "intent": "proposal", "priority": "stat",
        "code": {"text": "Emergency patient transport (102)"},
        "subject": _ref("Patient", patient_id), "authoredOn": now_iso(),
        "reasonCode": [{"text": reason}],
    }


def build_communication(patient_id: str, text: str, language: str) -> dict[str, Any]:
    return {
        "resourceType": "Communication", "id": new_id(), "status": "preparation",
        "medium": [{"text": "SMS"}], "language": language,
        "subject": _ref("Patient", patient_id),
        "payload": [{"contentString": text}],
    }
