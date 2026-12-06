import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import main


@pytest.fixture
def gated(monkeypatch):
    monkeypatch.setattr(main.settings, "access_code", "demo-1234")
    return TestClient(main.app)


def test_api_needs_code_except_health(gated):
    assert gated.get("/api/health").status_code == 200
    assert gated.get("/api/dashboard").status_code == 401
    assert gated.get("/api/dashboard", headers={"X-Access-Code": "wrong"}).status_code == 401
    assert gated.get("/api/dashboard", headers={"X-Access-Code": "demo-1234"}).status_code == 200
    assert gated.get("/api/dashboard?code=demo-1234").status_code == 200  # EventSource path


def test_websocket_needs_code(gated):
    with gated.websocket_connect("/ws/live?visit=v1") as ws:
        assert json.loads(ws.receive_text()) == {"type": "error", "message": "access code required"}
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 4401


def test_no_code_configured_means_open(monkeypatch):
    monkeypatch.setattr(main.settings, "access_code", "")
    assert TestClient(main.app).get("/api/dashboard").status_code == 200
