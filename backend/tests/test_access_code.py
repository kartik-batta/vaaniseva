import json
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from app import main, sessions


@pytest.fixture
def clients(monkeypatch, tmp_path):
    monkeypatch.setattr(main.settings, "access_code", "demo-asha-123")
    monkeypatch.setattr(main.settings, "anm_access_code", "demo-anm-456")
    monkeypatch.setattr(main.settings, "admin_access_code", "demo-admin-789")
    monkeypatch.setattr(main.settings, "data_dir", tmp_path)
    monkeypatch.setattr(main.settings, "fhir_backend", "local")
    monkeypatch.setattr(main, "registry", sessions.Sessions())
    return [TestClient(main.app, base_url="https://testserver") for _ in range(3)]


def login(c, code="demo-asha-123"):
    r = c.post("/api/login", json={"code": code})
    assert r.status_code == 200, r.text
    assert "HttpOnly" in r.headers["set-cookie"] and "Secure" in r.headers["set-cookie"]
    return r.json()


def test_api_requires_cookie_not_old_code(clients):
    c = clients[0]
    assert c.get("/api/health").status_code == 200
    assert c.get("/api/dashboard").status_code == 401
    assert c.get("/api/dashboard", headers={"X-Access-Code": "demo-asha-123"}).status_code == 401
    assert c.get("/api/dashboard?code=demo-asha-123").status_code == 401
    assert c.post("/api/login", json={"code": "wrong"}).status_code == 401
    assert login(c)["role"] == "asha"
    assert c.get("/api/dashboard").status_code == 200


def test_websocket_requires_cookie(clients):
    with clients[0].websocket_connect("/ws/live?visit=v1&code=demo-asha-123") as ws:
        assert "session required" in json.loads(ws.receive_text())["message"]
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 4401


def test_fail_closed_without_explicit_local_mode(monkeypatch):
    monkeypatch.setattr(main.settings, "access_code", "")
    monkeypatch.setattr(main.settings, "local_dev", False)
    assert TestClient(main.app).get("/api/dashboard").status_code == 401
    monkeypatch.setattr(main.settings, "local_dev", True)
    assert TestClient(main.app).get("/api/dashboard").status_code == 200
    monkeypatch.setenv("K_SERVICE", "cloud")
    assert TestClient(main.app).get("/api/dashboard").status_code == 401


def test_roles_and_workspace_isolation(clients):
    a, b, admin = clients
    assert login(a)["workspace"] != login(b)["workspace"]
    for path in ("/api/audit", "/api/metrics", "/api/eval/tasks", "/api/eval/recordings.zip?speaker=a"):
        assert a.get(path).status_code == 403
    assert a.post("/api/demo/reset").status_code == 403
    assert a.post("/api/sim/tool", json={}).status_code == 403
    assert a.post("/api/alerts/nope/ack").status_code == 403
    assert login(admin, "demo-admin-789")["role"] == "admin"
    payload = {"visit_id": "same-visit", "name": "get_beneficiary_history",
               "args": {"query": "Priya Devi MCP 4471"}, "user_text": "Priya Devi MCP 4471"}
    assert admin.post("/api/sim/tool", json=payload).json()["result"]["ok"]
    assert admin.post("/api/sim/tool", json={"visit_id": "same-visit", "name": "update_visit",
                      "args": {"danger_signs": ["convulsions"]}}).json()["result"]["ok"]
    assert admin.get("/api/visits/same-visit").status_code == 200
    assert a.get("/api/visits/same-visit").status_code == 404
    assert a.get("/api/dashboard").json()["alerts"] == []
    alert = admin.get("/api/dashboard").json()["alerts"][0]
    workspace = admin.get("/api/session").json()["workspace"]
    assert login(admin, "demo-anm-456") == {"workspace": workspace, "role": "anm"}
    assert admin.post(f"/api/alerts/{alert['id']}/ack").status_code == 200
    assert admin.post("/api/demo/reset").status_code == 403
    assert admin.get("/api/offline/notes").status_code == 403


def test_session_rotation_expiration_and_logout(clients):
    a, b, _ = clients
    login(a)
    old = a.cookies.get(sessions.COOKIE)
    workspace = a.get("/api/session").json()["workspace"]
    assert login(a, "demo-admin-789")["workspace"] == workspace
    assert a.cookies.get(sessions.COOKIE) != old
    b.cookies.set(sessions.COOKIE, old)
    assert b.get("/api/dashboard").status_code == 401
    session = main.registry.get(a.cookies.get(sessions.COOKIE))
    session.expires = 0
    assert a.get("/api/dashboard").status_code == 401
    login(a)
    assert a.post("/api/logout").status_code == 200
    assert a.get("/api/dashboard").status_code == 401


def test_csrf_rate_limit_and_duplicate_role_code(clients, monkeypatch):
    c = clients[0]
    assert c.post("/api/login", headers={"Origin": "https://evil.example"}, json={"code": "demo-asha-123"}).status_code == 403
    login(c)
    assert c.post("/api/logout", headers={"Origin": "https://evil.example"}).status_code == 403
    monkeypatch.setattr(sessions, "MAX_REQUESTS", 1)
    assert c.get("/api/dashboard").status_code == 200
    assert c.get("/api/dashboard").status_code == 429
    monkeypatch.setattr(main.settings, "admin_access_code", main.settings.access_code)
    assert clients[1].post("/api/login", json={"code": "demo-asha-123"}).status_code == 401


def test_workspace_header_and_exclusive_operation(clients):
    a, b, _ = clients
    own = login(a)["workspace"]
    other = login(b)["workspace"]
    assert a.get("/api/dashboard", headers={"X-Workspace": other}).status_code == 409
    assert a.get("/api/dashboard", headers={"X-Workspace": own}).status_code == 200
    session = main.registry.get(a.cookies.get(sessions.COOKIE))
    session.active = 1
    assert a.post("/api/logout").status_code == 409
    assert a.post("/api/login", json={"code": "demo-admin-789"}).status_code == 409
    session.active = 0
    session.exclusive = True
    assert a.get("/api/dashboard").status_code == 409


def test_admin_reset_is_scoped(clients):
    a, b, _ = clients
    login(a, "demo-admin-789")
    login(b, "demo-admin-789")
    for c in (a, b):
        assert c.post("/api/sim/tool", json={"visit_id": "shared-id", "name": "get_beneficiary_history",
            "args": {"query": "Priya Devi MCP 4471"}, "user_text": "Priya Devi MCP 4471"}).json()["result"]["ok"]
    assert a.post("/api/demo/reset").status_code == 200
    assert a.get("/api/visits/shared-id").status_code == 404
    assert b.get("/api/visits/shared-id").status_code == 200
