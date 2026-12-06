from fastapi.testclient import TestClient

from app.main import app


def test_sim_flow_and_dashboard():
    c = TestClient(app)
    c.post("/api/demo/reset")
    v = "api-visit"
    assert c.post("/api/sim/tool", json={"visit_id": v, "name": "get_beneficiary_history",
                                         "args": {"query": "Rekha Kumari MCP 3820"}, "user_text": "Rekha Kumari MCP 3820"}).json()["result"]["ok"]
    r = c.post("/api/sim/tool", json={"visit_id": v, "name": "update_visit",
                                      "args": {"gestational_weeks": 34, "bp_systolic": 128, "bp_diastolic": 82,
                                               "hb_g_dl": 6.8, "weight_kg": 60}}).json()
    assert r["visit"]["risk_level"] == "high"
    r = c.post("/api/sim/tool", json={"visit_id": v, "name": "save_visit", "args": {"confirmed": True},
                                      "user_text": "haan"}).json()
    assert not r["result"]["ok"], "simulation cannot fabricate a completed spoken read-back"
    d = c.get("/api/dashboard").json()
    assert d["visits_today"] == 0
    assert not c.get("/api/fhir/Observation").json()
    assert c.get("/api/health").json()["ok"]
