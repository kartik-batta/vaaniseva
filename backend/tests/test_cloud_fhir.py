"""Synthetic HTTP and persistence doubles; no cloud credentials or external calls."""
import copy

import pytest
from fastapi.testclient import TestClient

from app import cloud_fhir as cf, fhir, main, sessions
from app.persistence import MemoryRepository, Conflict
from safety_helpers import identify, complete_readback

PATH = "projects/demo-project/locations/asia-south1/datasets/synthetic/fhirStores/r4"


class CloudDouble:
    store_path = PATH
    def __init__(self):
        self.rows = {}
        self.executions = 0
        self.validations = 0
        self.fail_validation = False
        self.lose_response = False
        self.wrong_version = False

    async def check_r4(self):
        if self.wrong_version:
            raise cf.PublicationError("not R4")

    async def read(self, ref):
        return copy.deepcopy(self.rows.get(ref))

    async def validate(self, resource):
        self.validations += 1
        if self.fail_validation:
            raise cf.PublicationError("validation failed")
        return 0

    async def execute(self, bundle):
        self.executions += 1
        for e in bundle["entry"]:
            r = copy.deepcopy(e["resource"])
            r["meta"]["versionId"] = "1"
            r["meta"]["lastUpdated"] = "2026-12-06T00:00:00Z"
            self.rows[cf.resource_ref(r)] = r
        if self.lose_response:
            self.lose_response = False
            raise cf.PublicationError("lost response")


@pytest.fixture
def bundle():
    b = fhir.build_visit_bundle({"id": "ben-4471"}, {"bp_systolic": 150, "bp_diastolic": 100,
        "gestational_weeks": 30, "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": []}, "anc", [], "asha-test")
    enc = next(e["resource"]["id"] for e in b["entry"] if e["resource"]["resourceType"] == "Encounter")
    visit = {"id": "visit-test", "beneficiary_id": "ben-4471", "asha_id": "asha-test", "bundle_id": b["id"],
             "confirmed_revision": "revision", "encounter_id": enc}
    return visit, b


def test_scoped_graph_is_stable_and_closed(bundle):
    v, b = bundle
    first = cf.build_publication("a"*32, v, b)
    assert first == cf.build_publication("a"*32, v, b)
    other = cf.build_publication("b"*32, v, b)
    refs = {cf.resource_ref(e["resource"]) for e in first["entry"]}
    assert not refs.intersection(cf.resource_ref(e["resource"]) for e in other["entry"])
    cf.validate_graph(first)
    assert {e["resource"]["resourceType"] for e in first["entry"]} >= {"Patient", "Practitioner", "Encounter", "Observation"}
    assert all("profile" not in e["resource"]["meta"] for e in first["entry"])
    profiled = cf.build_publication("a"*32, v, b, abdm=True)
    mapped = {c["code"]: e["resource"]["meta"].get("profile", []) for e in profiled["entry"]
              for c in e["resource"].get("code", {}).get("coding", [])}
    assert mapped["85354-9"] == [fhir.NRCES + "ObservationVitalSigns"]
    assert mapped["29463-7"] == [fhir.NRCES + "ObservationBodyMeasurement"]
    assert mapped["718-7"] == [fhir.NRCES + "Observation"]
    assert mapped["49051-6"] == []


def test_wrong_patient_and_missing_reference_block(bundle):
    v, b = bundle
    b["entry"][0]["resource"]["subject"]["reference"] = "Patient/ben-5102"
    with pytest.raises(cf.PublicationError, match="Wrong-patient"):
        cf.build_publication("a"*32, v, b)
    b["entry"][0]["resource"]["subject"]["reference"] = "Patient/ben-4471"
    b["entry"][0]["resource"]["participant"][0]["individual"]["reference"] = "Practitioner/unknown"
    with pytest.raises(cf.PublicationError, match="Unresolved"):
        cf.build_publication("a"*32, v, b)


@pytest.mark.parametrize("field,value", [("value", float("nan")), ("system", "other")])
def test_bad_quantity_rejected(bundle, field, value):
    v, b = bundle
    bp = next(e["resource"] for e in b["entry"] if e["resource"].get("component"))
    bp["component"][0]["valueQuantity"][field] = value
    with pytest.raises(cf.PublicationError):
        cf.build_publication("a"*32, v, b)


async def test_roundtrip_and_retry_no_duplicate_transaction(bundle):
    b = cf.build_publication("a"*32, *bundle)
    c = CloudDouble()
    one = await cf.reconcile(c, b)
    assert one["resource_count"] == len(b["entry"]) and not one["reconciled"]
    assert (await cf.reconcile(c, b))["reconciled"]
    assert c.executions == 1
    assert c.validations == 2 * len(b["entry"])


async def test_validation_or_wrong_version_blocks_transaction(bundle):
    b = cf.build_publication("a"*32, *bundle)
    c = CloudDouble()
    c.fail_validation = True
    with pytest.raises(cf.PublicationError):
        await cf.reconcile(c, b)
    assert c.executions == 0
    c.wrong_version = True
    with pytest.raises(cf.PublicationError):
        await cf.reconcile(c, b)
    assert c.executions == 0


async def test_partial_and_mismatched_graph_not_overwritten(bundle):
    b = cf.build_publication("a"*32, *bundle)
    c = CloudDouble()
    r = b["entry"][0]["resource"]
    c.rows[cf.resource_ref(r)] = copy.deepcopy(r)
    with pytest.raises(cf.PublicationError, match="Partial"):
        await cf.reconcile(c, b)
    c.rows = {cf.resource_ref(e["resource"]): copy.deepcopy(e["resource"]) for e in b["entry"]}
    c.rows[cf.resource_ref(r)]["active"] = False
    with pytest.raises(cf.PublicationError, match="mismatched"):
        await cf.reconcile(c, b)
    assert c.executions == 0


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    repo = MemoryRepository()
    ws = main.Workspace(True, durable=repo)
    with ws.store.atomic():
        ws.auth = {"test": True}
    return ws, repo


async def committed(ws):
    r = ws.router("visit-a")
    await identify(r)
    result = await r.call("update_visit", {"gestational_weeks": 30, "bp_systolic": 150,
        "bp_diastolic": 100, "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": []})
    assert result["complete"]
    await complete_readback(r)
    r.on_user_text("confirm save")
    assert (await r.call("save_visit", {"confirmed": True}))["ok"]
    return r


async def test_lost_response_reconciled_after_restart(workspace):
    ws, repo = workspace
    await committed(ws)
    c = CloudDouble()
    c.lose_response = True
    with pytest.raises(cf.PublicationError):
        await cf.publish_visit(ws, "visit-a", c)
    assert ws.store.fhir_publications["visit-a"]["status"] == "pending"
    restored = main.Workspace(True, ws.id, repo.load(ws.id), repo)
    result = await cf.publish_visit(restored, "visit-a", c)
    assert result["status"] == "verified" and result["evidence"]["reconciled"]
    assert c.executions == 1 and len(restored.store.visits) == len(restored.store.incentives) == 1
    after = main.Workspace(True, ws.id, repo.load(ws.id), repo)
    assert cf.receipt(after.store.fhir_publications["visit-a"]) == result


async def test_missing_consent_or_changed_destination_rejected(workspace):
    ws, _ = workspace
    c = CloudDouble()
    with pytest.raises(cf.PublicationError):
        await cf.publish_visit(ws, "visit-a", c)
    await committed(ws)
    c.lose_response = True
    with pytest.raises(cf.PublicationError):
        await cf.publish_visit(ws, "visit-a", c)
    c.store_path = PATH + "-other"
    with pytest.raises(cf.PublicationError, match="intent changed"):
        await cf.publish_visit(ws, "visit-a", c)
    assert c.executions == 1


async def test_remote_validation_and_transaction_response_contract(monkeypatch):
    c = cf.HealthcareClient(PATH)
    async def response(*args, **kwargs):
        return {"resourceType": "OperationOutcome", "issue": [{"severity": "error"}]}
    monkeypatch.setattr(c, "request", response)
    with pytest.raises(cf.PublicationError):
        await c.validate({"resourceType": "Patient"})
    with pytest.raises(cf.PublicationError):
        await c.execute({"entry": [{}]})
    async def success(*args, **kwargs):
        return {"resourceType": "Bundle", "type": "transaction-response", "entry": [{"response": {"status": "201 Created"}}]}
    monkeypatch.setattr(c, "request", success)
    await c.execute({"entry": [{}]})
    with pytest.raises(cf.PublicationError):
        cf.HealthcareClient("https://evil.example")


def test_publish_route_role_and_workspace_scope(monkeypatch, tmp_path):
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main.settings, "access_code", "asha-fixture")
    monkeypatch.setattr(main.settings, "admin_access_code", "admin-fixture")
    repo = MemoryRepository()
    monkeypatch.setattr(main, "repository", repo)
    monkeypatch.setattr(main, "registry", sessions.DurableSessions(repo, lambda wid, row: main.Workspace(True, wid, row, repo)))
    monkeypatch.setattr(main, "cloud_fhir", CloudDouble())
    client = TestClient(main.app, base_url="https://testserver")
    assert client.post("/api/visits/visit-a/publish").status_code == 401
    assert client.post("/api/login", json={"code": "asha-fixture"}).status_code == 200
    assert client.post("/api/visits/visit-a/publish").status_code == 403
    assert client.post("/api/login", json={"code": "admin-fixture"}).status_code == 200
    assert client.post("/api/visits/visit-a/publish").status_code == 404
    assert client.get("/api/visits/visit-a/publication").status_code == 404


async def test_actual_store_configuration_must_match_r4_contract(monkeypatch):
    c = cf.HealthcareClient(PATH)
    config = {"version": "R4", "enableUpdateCreate": True}
    async def response(method, url, *args, **kwargs):
        if url.endswith("/metadata"):
            return {"resourceType": "CapabilityStatement", "fhirVersion": "4.0.1"}
        return config
    monkeypatch.setattr(c, "request", response)
    await c.check_r4()
    config["disableReferentialIntegrity"] = True
    with pytest.raises(cf.PublicationError):
        await c.check_r4()


def test_shell_syntax_and_deploy_only_with_existing_store(tmp_path):
    import os
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for script in ("cloud_run.sh", "setup_fhir_store.sh"):
        subprocess.run(["bash", "-n", str(root / "deploy" / script)], check=True)
    # Stub gcloud; no cloud credentials or commands leave the test process.
    stub = tmp_path / "gcloud"
    stub.write_text("#!/bin/bash\nprintf '%s\\n' \"$*\" >> \"$CALLS\"\nif [[ \"$*\" == 'run services describe'* ]]; then echo https://fixture.run.app; fi\n")
    stub.chmod(0o755)
    calls = tmp_path / "calls.txt"
    env = {**os.environ, "PATH": str(tmp_path) + ":" + os.environ["PATH"], "CALLS": str(calls),
           "PROJECT": "demo-project", "DEPLOY_ONLY": "true", "FHIR_BACKEND": "gcp",
           "FHIR_STORE_PATH": PATH, "STATE_BACKEND": "firestore", "ADMIN_SECRET": "fixture-admin",
           "RUNTIME_SA": "runtime@demo-project.iam.gserviceaccount.com", "CREATE_FHIR_STORE": "false"}
    subprocess.run(["bash", "deploy/cloud_run.sh"], cwd=root, env=env, check=True, capture_output=True)
    commands = calls.read_text()
    assert "FHIR_STORE_PATH=" + PATH in commands and "STATE_BACKEND=firestore" in commands
    assert "--service-account runtime@demo-project.iam.gserviceaccount.com" in commands
    assert "healthcare datasets create" not in commands and "services enable" not in commands
    env["STATE_BACKEND"] = "memory"
    assert subprocess.run(["bash", "deploy/cloud_run.sh"], cwd=root, env=env, capture_output=True).returncode != 0
