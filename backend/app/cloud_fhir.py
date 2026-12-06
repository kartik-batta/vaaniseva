"""Synthetic-only cloud publication of an already committed local visit.

No external HTTP call is made inside the Firestore atomic mutation.
Cloud IDs are deterministic opaque UUIDs, scoped to workspace and visit.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import re
import uuid
import time

from . import fhir
from .persistence import PersistenceError

PATH = re.compile(r"projects/[A-Za-z0-9_-]+/locations/[a-z0-9-]+/datasets/[A-Za-z0-9_-]+/fhirStores/[A-Za-z0-9_-]+")
TYPES = {"Patient", "Practitioner", "Encounter", "Observation", "Condition"}
TAG_SYSTEM = "https://vaaniseva.example/synthetic-workspace"
# Explicit candidate mapping for the published ABDM 6.5.0 guide, not its preview successor.
ABDM = {t: fhir.NRCES + t for t in TYPES if t != "Observation"}
OBS_PROFILES = {"718-7": "Observation", "85354-9": "ObservationVitalSigns",
                "8310-5": "ObservationVitalSigns", "9279-1": "ObservationVitalSigns",
                "29463-7": "ObservationBodyMeasurement"}


def profile_for(resource):
    if resource["resourceType"] != "Observation":
        return ABDM.get(resource["resourceType"])
    code = next((c.get("code") for c in resource.get("code", {}).get("coding", []) if c.get("system") == fhir.LOINC), None)
    profile = OBS_PROFILES.get(code)
    return fhir.NRCES + profile if profile else None


class PublicationError(PersistenceError):
    pass


def require(ok, message):
    if not ok:
        raise PublicationError(message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def resource_ref(resource):
    return f"{resource['resourceType']}/{resource['id']}"


def build_publication(workspace_id, visit, local_bundle, *, abdm=False):
    """Construct a stable, closed transaction graph from the confirmed local record."""
    require(bool(re.fullmatch(r"[a-f0-9]{32}", workspace_id)), "Invalid workspace")
    require(bool(visit.get("confirmed_revision")) and visit.get("bundle_id") == local_bundle.get("id"),
            "Committed revision and bundle required")
    require(local_bundle.get("type") == "transaction" and isinstance(local_bundle.get("entry"), list),
            "Local transaction bundle required")
    pid, aid = visit["beneficiary_id"], visit["asha_id"]
    require(pid in {"ben-4471", "ben-3820", "ben-5102", "ben-7730"}, "Only synthetic seed patients supported")
    ns = uuid.UUID(workspace_id)
    def scoped(ref):
        # Per visit identities avoid shared-resource overwrites across separate transactions.
        return str(uuid.uuid5(ns, f"vs31:{visit['id']}:{ref}"))
    originals = [copy.deepcopy(e["resource"]) for e in local_bundle["entry"]]
    patient = {"resourceType": "Patient", "id": pid, "active": True,
               "name": [{"text": "Synthetic demo patient"}],
               "identifier": [{"system": "https://vaaniseva.example/demo-patient", "value": scoped("Patient/" + pid)}]}
    practitioner = {"resourceType": "Practitioner", "id": aid, "active": True,
                    "name": [{"text": "Synthetic ASHA"}],
                    "identifier": [{"system": "https://vaaniseva.example/demo-worker", "value": scoped("Practitioner/" + aid)}]}
    require(sum(r.get("resourceType") == "Encounter" for r in originals) == 1, "Exactly one encounter required")
    require(all(r.get("resourceType") in {"Encounter", "Observation", "Condition"} for r in originals),
            "Unexpected local resource")
    encounter = next(r for r in originals if r["resourceType"] == "Encounter")
    require(encounter.get("id") == visit["encounter_id"], "Encounter mismatch")
    for r in originals:
        require(r.get("subject", {}).get("reference") == "Patient/" + pid, "Wrong-patient local resource")
        if r["resourceType"] != "Encounter":
            require(r.get("encounter", {}).get("reference") == "Encounter/" + encounter["id"], "Encounter reference mismatch")
    resources = [patient, practitioner, *originals]
    mapping = {resource_ref(r): r["resourceType"] + "/" + scoped(resource_ref(r)) for r in resources}
    require(len(mapping) == len(resources), "Duplicate local resource")
    def rewrite(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k == "reference":
                    require(isinstance(v, str) and v in mapping, "Unresolved or external reference")
                    obj[k] = mapping[v]
                else:
                    rewrite(v)
        elif isinstance(obj, list):
            for v in obj:
                rewrite(v)
    for r in resources:
        ref = resource_ref(r)
        r["id"] = mapping[ref].split("/")[1]
        r["meta"] = {"tag": [{"system": TAG_SYSTEM, "code": scoped("workspace-tag")}]}
        if abdm and (profile := profile_for(r)):
            r["meta"]["profile"] = [profile]
        rewrite(r)
    bundle = {"resourceType": "Bundle", "id": scoped("Bundle/" + local_bundle["id"]),
              "type": "transaction", "timestamp": local_bundle["timestamp"],
              "entry": [{"fullUrl": "urn:uuid:" + r["id"], "resource": r,
                         "request": {"method": "PUT", "url": resource_ref(r)}} for r in resources]}
    validate_graph(bundle)
    return bundle


def validate_graph(bundle):
    """Local supported-resource structural and reference checks; not a full R4 validator."""
    require(bundle.get("resourceType") == "Bundle" and bundle.get("type") == "transaction", "Transaction required")
    entries = bundle.get("entry", [])
    require(isinstance(entries, list) and 3 <= len(entries) <= 64, "Invalid transaction size")
    refs = set()
    patients, encounters = [], []
    for entry in entries:
        r = entry["resource"]
        ref = resource_ref(r)
        require(r["resourceType"] in TYPES and bool(re.fullmatch(r"[a-f0-9-]{36}", r["id"])), "Invalid resource identity")
        require(ref not in refs and entry["request"] == {"method": "PUT", "url": ref}
                and entry["fullUrl"] == "urn:uuid:" + r["id"], "Duplicate or malformed entry")
        refs.add(ref)
        if r["resourceType"] == "Patient":
            patients.append(ref)
        elif r["resourceType"] == "Encounter":
            encounters.append(ref)
    require(len(patients) == len(encounters) == 1, "Single patient and encounter required")
    def check_refs(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "reference":
                    require(isinstance(v, str) and v in refs, "Dangling reference")
                else:
                    check_refs(v)
        elif isinstance(node, list):
            for child in node:
                check_refs(child)
    def quantity(q):
        require(type(q.get("value")) in (int, float) and math.isfinite(q["value"])
                and q.get("system") == "http://unitsofmeasure.org" and bool(q.get("code")), "Invalid UCUM quantity")
    for entry in entries:
        r = entry["resource"]
        check_refs(r)
        t = r["resourceType"]
        if t in {"Encounter", "Observation", "Condition"}:
            require(r.get("subject", {}).get("reference") == patients[0], "Patient mismatch")
        if t in {"Observation", "Condition"}:
            require(r.get("encounter", {}).get("reference") == encounters[0] and bool(r.get("code")), "Invalid clinical resource")
        if t == "Encounter":
            require(r.get("status") == "finished" and bool(r.get("class")) and bool(r.get("period")), "Incomplete encounter")
        if t == "Observation":
            require(r.get("status") == "final" and bool(r.get("effectiveDateTime")), "Incomplete observation")
            values = [k for k in r if k.startswith("value")]
            require((len(values) == 1 and not r.get("component")) or (not values and bool(r.get("component"))),
                    "Invalid observation value")
            if "valueQuantity" in r:
                quantity(r["valueQuantity"])
            if "valueBoolean" in r:
                require(type(r["valueBoolean"]) is bool, "Invalid boolean observation")
            if "valueString" in r:
                require(isinstance(r["valueString"], str) and bool(r["valueString"]), "Invalid text observation")
            require(all(k in {"valueBoolean", "valueQuantity", "valueString"} for k in values), "Unsupported observation value")
            for c in r.get("component", []):
                require(bool(c.get("code")), "Missing component code")
                quantity(c["valueQuantity"])
        if t == "Condition":
            require(any(c.get("code") == "provisional" for c in r.get("verificationStatus", {}).get("coding", [])),
                    "Screening condition must remain provisional")


def same_resource(expected, actual):
    """Compare complete clinical content; ignore only server-managed meta version/time."""
    a, b = copy.deepcopy(expected), copy.deepcopy(actual)
    for r in (a, b):
        for k in ("versionId", "lastUpdated"):
            r.get("meta", {}).pop(k, None)
        if not r.get("meta"):
            r.pop("meta", None)
    return a == b


class HealthcareClient:
    def __init__(self, store_path):
        require(bool(PATH.fullmatch(store_path)), "Invalid FHIR store path")
        self.store_path = store_path
        self.store_url = "https://healthcare.googleapis.com/v1/" + store_path
        self.base = self.store_url + "/fhir"
        self.validation_base = "https://healthcare.googleapis.com/v1beta1/" + store_path + "/fhir"

    async def request(self, method, url, body=None, params=None, allow_missing=False):
        import google.auth
        import google.auth.transport.requests
        import httpx
        try:
            def token():
                creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-healthcare"])
                creds.refresh(google.auth.transport.requests.Request())
                return creds.token
            access = await asyncio.to_thread(token)
            async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
                response = await client.request(method, url, json=body, params=params,
                    headers={"Authorization": "Bearer " + access, "Content-Type": "application/fhir+json",
                             "Accept": "application/fhir+json"})
            if allow_missing and response.status_code == 404:
                return None
            if not 200 <= response.status_code < 300:
                raise PublicationError(f"Healthcare API returned HTTP {response.status_code}; publication unverified")
            data = response.json()
            require(isinstance(data, dict), "Invalid Healthcare API response")
            return data
        except PublicationError:
            raise
        except Exception as exc:
            raise PublicationError("Healthcare API unavailable or outcome unknown; reconcile before retrying") from exc

    async def check_r4(self):
        configuration = await self.request("GET", self.store_url)
        require(configuration.get("version") == "R4" and configuration.get("enableUpdateCreate") is True
                and not configuration.get("disableReferentialIntegrity") and not configuration.get("disableResourceVersioning"),
                "Store requires R4, update-create, referential integrity and resource versioning")
        result = await self.request("GET", self.base + "/metadata")
        require(result.get("resourceType") == "CapabilityStatement" and result.get("fhirVersion") == "4.0.1",
                "FHIR store must report R4 (4.0.1)")

    async def read(self, ref):
        require(bool(re.fullmatch(r"(Patient|Practitioner|Encounter|Observation|Condition)/[a-f0-9-]{36}", ref)),
                "Invalid resource reference")
        return await self.request("GET", self.base + "/" + ref, allow_missing=True)

    async def validate(self, r):
        profiles = r.get("meta", {}).get("profile", [])
        outcome = await self.request("POST", self.validation_base + "/" + r["resourceType"] + "/$validate",
                                     r, {"profile": profiles[0]} if profiles else None)
        issues = outcome.get("issue")
        require(outcome.get("resourceType") == "OperationOutcome" and isinstance(issues, list) and bool(issues)
                and all(i.get("severity") in {"information", "warning"} for i in issues),
                "FHIR validation failed or evidence missing")
        return sum(i["severity"] == "warning" for i in issues)

    async def execute(self, bundle):
        response = await self.request("POST", self.base, bundle)
        entries = response.get("entry", [])
        require(response.get("resourceType") == "Bundle" and response.get("type") == "transaction-response"
                and len(entries) == len(bundle["entry"]) and all(
                    re.fullmatch(r"20[01](?: .*)?", str(e.get("response", {}).get("status", ""))) for e in entries),
                "FHIR transaction response incomplete or failed")


async def reconcile(client, bundle):
    """Read-before-write, validate and execute only if no resources exist.

    A partial/mismatched graph never gets overwritten automatically.
    An unknown outcome is recovered by rereading the same IDs.
    """
    validate_graph(bundle)
    await client.check_r4()
    resources = [e["resource"] for e in bundle["entry"]]
    coverage = {"explicit_profile_resources": sum(bool(r.get("meta", {}).get("profile")) for r in resources),
                "base_only_resources": sum(not r.get("meta", {}).get("profile") for r in resources)}
    async def reads():
        return [await client.read(resource_ref(r)) for r in resources]
    observed = await reads()
    if any(v is not None for v in observed):
        require(all(v is not None and same_resource(r, v) for r, v in zip(resources, observed)),
                "Partial or mismatched cloud graph; administrator review required")
        warnings = sum([await client.validate(r) for r in resources])
        return {"resource_count": len(resources), "reconciled": True, "validation_warnings": warnings, **coverage}
    warnings = sum([await client.validate(r) for r in resources])
    await client.execute(bundle)
    observed = await reads()
    require(all(v is not None and same_resource(r, v) for r, v in zip(resources, observed)),
            "Cloud transaction read-back mismatch; publication unverified")
    return {"resource_count": len(resources), "reconciled": False, "validation_warnings": warnings, **coverage}


async def publish_visit(workspace, visit_id, client, *, abdm=False):
    """Persist intent before network I/O; return verified only after durable receipt."""
    store = workspace.store
    require(bool(store.repository), "Cloud publication requires durable workspace storage")
    visit = next((v for v in store.visits if v["id"] == visit_id), None)
    require(visit is not None, "Unknown committed visit")
    require(visit.get("confirmed_via") in {"voice", "screen tap (offline note)"} and any(
        e.get("action") == "visit_saved" and e.get("visit_id") == visit_id
        and e.get("revision") == visit.get("confirmed_revision") and e.get("bundle_id") == visit.get("bundle_id")
        and e.get("beneficiary_id") == visit.get("beneficiary_id") and e.get("confirmation")
        for e in store.audit), "Committed confirmation evidence missing")
    local = store.fhir.resources.get("Bundle", {}).get(visit["bundle_id"])
    require(local is not None, "Committed local bundle missing")
    intent = store.fhir_publications.get(visit_id)
    if intent is None:
        bundle = build_publication(workspace.id, visit, local, abdm=abdm)
        with store.atomic():
            intent = {"status": "pending", "destination": client.store_path, "abdm_requested": abdm,
                      "revision": visit["confirmed_revision"], "bundle": bundle, "sha256": fingerprint(bundle)}
            store.fhir_publications[visit_id] = intent
            store.log("fhir_publication_prepared", visit_id=visit_id, revision=intent["revision"])
    require(intent["destination"] == client.store_path and intent["abdm_requested"] == abdm
            and intent["revision"] == visit["confirmed_revision"] and intent["sha256"] == fingerprint(intent["bundle"]),
            "Publication intent changed; administrator review required")
    # A persisted attempt lease guards against competing process snapshots. A timed-out
    # external commit can still finish; deterministic resource IDs remain mandatory.
    require(intent.get("lease_until", 0) <= time.time(), "Publication attempt in progress; reconcile after lease expiry")
    attempt = str(uuid.uuid4())
    with store.atomic():
        intent.update(status="pending", attempt=attempt, lease_until=time.time() + 240)
        intent.pop("verified_at", None)
        intent.pop("evidence", None)
    try:
        evidence = await asyncio.wait_for(reconcile(client, intent["bundle"]), timeout=180)
    except (PublicationError, asyncio.TimeoutError):
        with store.atomic():
            intent.update(status="pending", lease_until=0)
            store.log("fhir_publication_unverified", visit_id=visit_id, revision=intent["revision"])
        raise PublicationError("Cloud publication unverified; check configuration and reconcile the original visit")
    with store.atomic():
        intent.update(status="verified", verified_at=fhir.now_iso(), evidence=evidence, lease_until=0)
        store.log("fhir_publication_verified", visit_id=visit_id, revision=intent["revision"],
                  resource_count=evidence["resource_count"], sha256=intent["sha256"])
    return receipt(intent)


def receipt(intent):
    if not intent:
        return {"status": "not_published"}
    return {k: intent[k] for k in ("status", "revision", "sha256", "verified_at", "evidence", "abdm_requested") if k in intent}
