"""Deterministic provider doubles only; no real SMS, real patients or paid calls."""
import pytest

from app import actions, main, sessions
from app.persistence import MemoryRepository, Conflict
from app.store import Store
from safety_helpers import identify, complete_readback
from fastapi.testclient import TestClient

class Gateway:
    destination = "test-destination"
    masked_recipient = "••••1234"
    def __init__(self):
        self.posts = 0
        self.gets = 0
        self.lost = False
        self.status = "delivered"
    async def submit(self, action_id):
        self.posts += 1
        if self.lost:
            raise actions.ActionError("lost response")
        return {"sid": "SM"+"a"*32, "provider_status": "sent"}
    async def fetch(self, action_id, sid):
        self.gets += 1
        return {"sid": sid, "provider_status": self.status}

@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    repo = MemoryRepository()
    ws = main.Workspace(True,durable=repo)
    with ws.store.atomic():
        ws.auth = {"test":True}
    return ws,repo

async def seed(ws):
    r = ws.router("visit-test")
    await identify(r)
    out = await r.call("update_visit", {"gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,
        "hb_g_dl":7.2,"weight_kg":56,"danger_signs":[]})
    assert out["complete"]
    await complete_readback(r)
    r.on_user_text("confirm save")
    assert (await r.call("save_visit",{"confirmed":True}))["ok"]
    assert (await r.call("book_referral",{"facility":"PHC","urgency":"today","reason":"test"}))["ok"]
    sms = await r.call("notify_beneficiary",{"message_type":"referral"})
    assert sms["ok"]
    return sms["sms_id"]

def proposed(ws, sms, gateway):
    with ws.store.atomic():
        return actions.propose(ws.store,sms,gateway)

def authorized(ws, sms, gateway):
    a = proposed(ws,sms,gateway)
    with ws.store.atomic():
        return actions.authorize(ws.store,a["id"],a["revision"],True,gateway,"admin")

async def test_delivery_requires_get_and_survives_restart(workspace):
    ws,repo=workspace
    sms=await seed(ws)
    g=Gateway()
    a=authorized(ws,sms,g)
    assert a["phase"]=="authorized"
    assert (await actions.process(ws.store,a["id"],g))["phase"]=="queued"
    assert g.posts==1 and not a["delivery_evidence"]
    ws=main.Workspace(True,ws.id,repo.load(ws.id),repo)
    r=await actions.process(ws.store,a["id"],g)
    assert r["phase"]=="confirmed" and r["delivery_evidence"]["source"]=="authenticated_message_get"
    assert (await actions.process(ws.store,a["id"],g))["phase"]=="confirmed"
    assert g.posts==g.gets==1
    assert len(ws.store.visits)==len(ws.store.incentives)==1

async def test_unknown_submission_never_resends(workspace):
    ws,repo=workspace
    g=Gateway(); g.lost=True
    a=authorized(ws,await seed(ws),g)
    result=await actions.process(ws.store,a["id"],g)
    assert result["phase"]=="queued" and result["provider_status"]=="submission_unknown"
    ws=main.Workspace(True,ws.id,repo.load(ws.id),repo)
    assert (await actions.process(ws.store,a["id"],g))["sid"] is None
    assert g.posts==1 and g.gets==0

async def test_stale_snapshot_fails_before_submit(workspace):
    ws,repo=workspace;g=Gateway()
    a=authorized(ws,await seed(ws),g)
    stale=main.Workspace(True,ws.id,repo.load(ws.id),repo)
    await actions.process(ws.store,a["id"],g)
    with pytest.raises(Conflict):
        await actions.process(stale.store,a["id"],g)
    assert g.posts==1

async def test_authorization_expiry_and_destination_binding(workspace):
    ws,_=workspace;g=Gateway()
    a=proposed(ws,await seed(ws),g)
    for rev,consent in (("wrong",True),(a["revision"],False)):
        with pytest.raises(actions.ActionError):
            with ws.store.atomic():
                actions.authorize(ws.store,a["id"],rev,consent,g,"admin")
    with ws.store.atomic():
        a=actions.authorize(ws.store,a["id"],a["revision"],True,g,"admin")
        a["authorization"]["expires_at"]="2000-01-01T00:00:00+00:00"
    with pytest.raises(actions.ActionError,match="expired"):
        await actions.process(ws.store,a["id"],g)
    g.destination="changed"
    with pytest.raises(actions.ActionError,match="changed"):
        await actions.process(ws.store,a["id"],g)
    assert not g.posts

async def test_failed_receipt_terminal_and_backoff(workspace):
    ws,_=workspace;g=Gateway()
    a=authorized(ws,await seed(ws),g)
    await actions.process(ws.store,a["id"],g)
    g.status="sent"
    assert (await actions.process(ws.store,a["id"],g))["phase"]=="queued"
    with pytest.raises(actions.ActionError,match="next receipt"):
        await actions.process(ws.store,a["id"],g)
    with ws.store.atomic():
        a["next_check_at"]="2000-01-01T00:00:00+00:00"
    g.status="undelivered"
    assert (await actions.process(ws.store,a["id"],g))["phase"]=="failed"
    assert g.posts==1 and g.gets==2

async def test_provider_receipt_matches_exact_generic_payload(monkeypatch):
    g=actions.TwilioGateway("AC"+"a"*32,"fixture-token","+15555550101","+15555550102")
    calls=[]
    async def request(method,url,data=None):
        calls.append((method,url,data))
        return {"sid":"SM"+"b"*32,"account_sid":g.account,"from":g.sender,"to":g.recipient,
                "body":actions.test_message("opaque"),"status":"delivered"}
    monkeypatch.setattr(g,"request",request)
    r=await g.submit("opaque")
    assert calls[0][2]["Body"]==actions.test_message("opaque")
    assert await g.fetch("opaque",r["sid"])==r
    with pytest.raises(actions.ActionError,match="does not match"):
        await g.fetch("other",r["sid"])

async def test_followup_and_incentive_provenance(workspace):
    ws,repo=workspace
    await seed(ws)
    v=ws.store.visits[0]
    i=ws.store.incentives[0]
    assert i["amount_rs"]==300 and i["asha_id"]==v["asha_id"] and i["simulated"]
    with ws.store.atomic():
        assert ws.store.add_incentive(v["asha_id"],v)==i
    with pytest.raises(ValueError):
        ws.store.add_incentive("other",v)
    row=next(o for o in ws.store.outbox if o["channel"]=="voice_followup")
    with ws.store.atomic():
        actions.record_followup(ws.store,row["id"],"reported_attended","anm")
    restored=main.Workspace(True,ws.id,repo.load(ws.id),repo)
    row=next(o for o in restored.store.outbox if o["channel"]=="voice_followup")
    assert row["outcome"]["verified"] is False
    with pytest.raises(actions.ActionError):
        with restored.store.atomic():
            actions.record_followup(restored.store,row["id"],"not_reached","anm")
    assert restored.store.visits[0]["referral"]["availability"]["booking_confirmed"] is False
    assert all(o.get("simulated") is True for o in restored.store.outbox)

def test_api_roles_and_workspace_scope(monkeypatch,tmp_path):
    monkeypatch.setattr(main.settings,"data_dir",tmp_path)
    monkeypatch.setattr(main.settings,"access_code","asha-test")
    monkeypatch.setattr(main.settings,"admin_access_code","admin-test")
    repo=MemoryRepository()
    monkeypatch.setattr(main,"repository",repo)
    monkeypatch.setattr(main,"registry",sessions.DurableSessions(repo,lambda wid,row:main.Workspace(True,wid,row,repo)))
    monkeypatch.setattr(main,"test_gateway",Gateway())
    c=TestClient(main.app,base_url="https://testserver")
    assert c.post("/api/actions/sms/unknown/propose").status_code==401
    assert c.post("/api/login",json={"code":"asha-test"}).status_code==200
    assert c.post("/api/actions/sms/unknown/propose").status_code==403
    assert c.post("/api/login",json={"code":"admin-test"}).status_code==200
    assert c.post("/api/actions/sms/unknown/propose").status_code==503
    assert c.post("/api/actions/unknown/process").status_code==503
    assert c.get("/api/dashboard").json()["test_sms_enabled"]

def test_seed_phone_rejected():
    with pytest.raises(actions.ActionError, match="seed phone"):
        actions.TwilioGateway("AC"+"a"*32,"fixture-token","+15555550101","+919000004471")
