"""Deterministic restart/concurrency tests using a shared CAS fake, not a cloud claim."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main, sessions
from app.persistence import MemoryRepository, PersistenceError, Conflict, CapacityExceeded, encode, decode
from safety_helpers import identify, complete_readback


@pytest.fixture
def repo(monkeypatch, tmp_path):
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main.settings, "access_code", "demo-asha-test")
    monkeypatch.setattr(main.settings, "anm_access_code", "demo-anm-test")
    monkeypatch.setattr(main.settings, "admin_access_code", "demo-admin-test")
    monkeypatch.setattr(main.settings, "fhir_backend", "local")
    repo = MemoryRepository()
    monkeypatch.setattr(main, "repository", repo)
    monkeypatch.setattr(main, "registry", make_registry(repo))
    return repo


def make_registry(repo):
    return sessions.DurableSessions(repo, lambda wid, row: main.Workspace(True, wid, row, repo))


def create(repo):
    ws = main.Workspace(True, durable=repo)
    with ws.store.atomic():
        ws.auth = {"test": True}
    return ws


def reopen(repo, ws):
    return main.Workspace(True, ws.id, repo.load(ws.id), repo)


async def fill(ws, visit="visit-a", signs=None):
    r = ws.router(visit)
    await identify(r)
    out = await r.call("update_visit", {"gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
                "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": signs or []})
    assert out["complete"]
    return r


async def save(r):
    await complete_readback(r)
    r.on_user_text("confirm save")
    return await r.call("save_visit", {"confirmed": True})


async def test_restart_preserves_commit_revision_fhir_incentive_and_audit(repo):
    ws = create(repo)
    r = await fill(ws)
    assert (await save(r))["ok"]
    revision = r.state()["confirmed_revision"]
    restarted = reopen(repo, ws)
    rr = restarted.router("visit-a")
    assert rr.state()["saved"] and rr.state()["confirmed_revision"] == revision
    assert rr.state()["confirmation_state"] == "committed"
    assert (await rr.call("save_visit", {"confirmed": True}))["already_saved"]
    assert len(restarted.store.visits) == len(restarted.store.incentives) == 1
    assert restarted.store.fhir.counts()["Bundle"] == 1
    assert len([e for e in restarted.store.audit if e["action"] == "visit_saved"]) == 1
    assert len([o for o in restarted.store.outbox if o["channel"] == "register"]) == 1


async def test_restart_revokes_pending_confirmation(repo):
    ws = create(repo)
    r = await fill(ws)
    await complete_readback(r)
    r.on_user_text("confirm save")
    restored = reopen(repo, ws).router("visit-a")
    assert restored.state()["draft"] == r.state()["draft"]
    assert restored.state()["draft_revision"] == r.state()["draft_revision"]
    assert restored.state()["confirmation_state"] == "draft"
    assert not (await restored.call("save_visit", {"confirmed": True}))["ok"]
    assert (await save(restored))["ok"]


async def test_stale_writer_cannot_overwrite_or_duplicate(repo):
    ws = create(repo)
    a = await fill(ws)
    b = reopen(repo, ws).router("visit-a")
    await complete_readback(b)
    b.on_user_text("confirm save")
    assert (await save(a))["ok"]
    q = b.store.subscribe()
    with pytest.raises(Conflict):
        await b.call("save_visit", {"confirmed": True})
    assert b.store.unavailable and q.empty() and not b.store.visits
    r = reopen(repo, ws).router("visit-a")
    assert r.state()["saved"]
    assert len(r.store.visits) == len(r.store.incentives) == 1


async def test_lost_commit_response_requires_recovery_not_replay(repo, monkeypatch):
    ws = create(repo)
    r = await fill(ws)
    await complete_readback(r)
    r.on_user_text("confirm save")
    original = repo.compare_and_swap
    def lost(*args):
        original(*args)
        raise PersistenceError("lost response")
    monkeypatch.setattr(repo, "compare_and_swap", lost)
    q = ws.store.subscribe()
    with pytest.raises(PersistenceError):
        await r.call("save_visit", {"confirmed": True})
    assert not ws.store.visits and q.empty()
    monkeypatch.setattr(repo, "compare_and_swap", original)
    recovered = reopen(repo, ws).router("visit-a")
    assert (await recovered.call("save_visit", {"confirmed": True}))["already_saved"]
    assert len(recovered.store.visits) == len(recovered.store.incentives) == 1


async def test_concurrent_local_saves_one_effect(repo):
    ws = create(repo)
    r = await fill(ws)
    await complete_readback(r)
    r.on_user_text("confirm save")
    a, b = await asyncio.gather(r.call("save_visit", {"confirmed": True}), r.call("save_visit", {"confirmed": True}))
    assert a["ok"] and b["ok"]
    persisted = reopen(repo, ws).store
    assert len(persisted.visits) == len(persisted.incentives) == 1


async def test_action_receipts_survive_restart_and_patient_switch(repo):
    ws = create(repo)
    r = await fill(ws, signs=["vaginal_bleeding"])
    r.on_user_text("confirm 102 transport")
    first = await r.call("request_transport", {"reason": "bleeding"})
    assert first["ok"]
    r = reopen(repo, ws).router("visit-a")
    await identify(r, "Meena Kumari", "5102")
    await identify(r)
    await r.call("update_visit", {"danger_signs": ["vaginal_bleeding"]})
    again = await r.call("request_transport", {"reason": "retry"})
    assert again["ok"] and again["dispatch_id"] == first["dispatch_id"]
    assert len([o for o in r.store.outbox if o["channel"] == "102"]) == 1
    assert len(r.store.alerts) == 1


async def test_referral_sms_and_ack_are_durable(repo):
    ws = create(repo)
    r = await fill(ws)
    assert (await save(r))["ok"]
    args = {"facility": "PHC", "urgency": "today", "reason": "high risk"}
    ref = await r.call("book_referral", args)
    sms = await r.call("notify_beneficiary", {"message_type": "referral"})
    ws = reopen(repo, ws)
    r = ws.router("visit-a")
    assert (await r.call("book_referral", args))["appointment"] == ref["appointment"]
    assert (await r.call("notify_beneficiary", {"message_type": "referral"}))["sms_id"] == sms["sms_id"]
    alert = ws.store.alerts[0]
    with ws.store.atomic():
        ws.store.ack_alert(alert["id"], "anm")
    ws = reopen(repo, ws)
    assert ws.store.alerts[0]["status"] == "acknowledged"
    assert len(ws.store.fhir.search("Appointment")) == len(ws.store.fhir.search("Communication")) == 1
    assert len([o for o in ws.store.outbox if o["channel"] == "sms"]) == 1


def test_cookie_recovery_rotation_and_revocation(repo, monkeypatch):
    c = TestClient(main.app, base_url="https://testserver")
    assert c.post("/api/login", json={"code": "demo-admin-test"}).status_code == 200
    initial = c.get("/api/session").json()
    old_cookie = c.cookies.get(sessions.COOKIE)
    assert c.post("/api/sim/tool", json={"visit_id": "v1", "name": "get_beneficiary_history",
        "args": {"query": "Priya Devi MCP 4471"}, "user_text": "Priya Devi MCP 4471"}).json()["result"]["ok"]
    monkeypatch.setattr(main, "registry", make_registry(repo))
    assert c.get("/api/session").json() == initial
    assert c.get("/api/visits/v1").json()["identity_verified"]
    assert c.post("/api/demo/reset").status_code == 409
    assert c.post("/api/login", json={"code": "demo-anm-test"}).json()["workspace"] == initial["workspace"]
    stale = TestClient(main.app, base_url="https://testserver")
    stale.cookies.set(sessions.COOKIE, old_cookie)
    monkeypatch.setattr(main, "registry", make_registry(repo))
    assert stale.get("/api/dashboard").status_code == 401
    assert c.get("/api/visits/v1").status_code == 403
    assert c.post("/api/logout").status_code == 200
    monkeypatch.setattr(main, "registry", make_registry(repo))
    assert c.get("/api/dashboard").status_code == 401
    assert repo.load(initial["workspace"]) is not None  # signout does not erase records


def test_durable_workspace_isolation_and_unknown_cookie(repo):
    a = TestClient(main.app, base_url="https://testserver")
    b = TestClient(main.app, base_url="https://testserver")
    for c in (a, b):
        assert c.post("/api/login", json={"code": "demo-admin-test"}).status_code == 200
    assert a.get("/api/session").json()["workspace"] != b.get("/api/session").json()["workspace"]
    assert a.post("/api/sim/tool", json={"visit_id": "v1", "name": "get_beneficiary_history",
        "args": {"query": "Priya Devi MCP 4471"}, "user_text": "Priya Devi MCP 4471"}).json()["result"]["ok"]
    assert b.get("/api/visits/v1").status_code == 404
    forged = TestClient(main.app, base_url="https://testserver")
    forged.cookies.set(sessions.COOKIE, a.get("/api/session").json()["workspace"] + "." + "a" * 43)
    assert forged.get("/api/dashboard").status_code == 401


async def test_offline_upload_and_confirmation_idempotent_after_restart(repo):
    ws = create(repo)
    payload = {"transcript": "Priya Devi MCP 4471 no danger signs", "beneficiary_query": "4471",
               "visit_type": "anc", "gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
               "hb_g_dl": 7.2, "weight_kg": 56, "danger_signs": []}
    calls = []
    async def generate(**kw):
        calls.append(kw)
        return SimpleNamespace(text=json.dumps(payload))
    ws.offline.generate = generate
    note_id = "11111111-2222-4333-8444-555555555555"
    note = await ws.offline.ingest(b"fake-wav", "asha", None, note_id)
    assert note["status"] == "needs_review" and not ws.store.visits
    restored = reopen(repo, ws)
    retry = await restored.offline.ingest(b"fake-wav", "asha", None, note_id)
    assert retry["id"] == note_id and len(calls) == 1
    with pytest.raises(Conflict):
        await restored.offline.ingest(b"different", "asha", None, note_id)
    revision = retry["visit"]["draft_revision"]
    assert (await restored.offline.confirm(note_id, "asha", revision))["result"]["ok"]
    restored = reopen(repo, ws)
    assert restored.offline.notes[note_id]["status"] == "saved"
    assert (await restored.offline.confirm(note_id, "asha", revision))["result"]["ok"]
    assert len(restored.store.visits) == 1 and len(restored.store.incentives) == 1


def test_capacity_and_schema_fail_closed(repo, monkeypatch):
    ws = create(repo)
    old = repo.load(ws.id)
    with pytest.raises(CapacityExceeded):
        with ws.store.atomic():
            ws.store.audit.append({"large": "x" * 800_000})
    assert repo.load(ws.id) == old and not ws.store.audit
    with pytest.raises(PersistenceError):
        decode(b'{"schema":999,"state":{}}')
