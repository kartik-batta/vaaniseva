import io
import json
import wave

import pytest
from fastapi.testclient import TestClient

from app import main


def wav_bytes(seconds=0.2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "sample_tasks.json").write_text(json.dumps(
        [{"id": "anc-test", "language": "hinglish", "turns": ["Priya Devi", "haan"], "expect": {"saved": True}}]))
    monkeypatch.setattr(main.settings, "eval_dir", tmp_path)
    return TestClient(main.app), tmp_path


def test_upload_and_list_recordings(client):
    c, root = client
    assert c.get("/api/eval/tasks").json()[0]["recorded"] == [False, False]
    r = c.post("/api/eval/audio/anc-test/1?speaker=SPK-02", content=wav_bytes())
    assert r.status_code == 200, r.text
    assert (root / "audio" / "anc-test" / "1.wav").is_file()
    meta = json.loads((root / "audio" / "anc-test" / "1.json").read_text())
    assert meta["speaker"] == "spk-02" and meta["text"] == "haan"
    assert c.get("/api/eval/tasks").json()[0]["recorded"] == [False, True]


@pytest.mark.parametrize("path,body,code", [
    ("/api/eval/audio/unknown/0", None, 404),
    ("/api/eval/audio/anc-test/5", None, 400),
    ("/api/eval/audio/anc-test/0?speaker=a/b", None, 400),
    ("/api/eval/audio/anc-test/0", b"not a wav", 400),
])
def test_upload_rejects_bad_input(client, path, body, code):
    c, _ = client
    assert c.post(path, content=body if body is not None else wav_bytes()).status_code == code


def test_path_traversal_is_refused(client):
    c, root = client
    r = c.post("/api/eval/audio/..%2F..%2Fetc/0", content=wav_bytes())
    assert r.status_code in (404, 405)  # 405 when the built SPA catch-all route is mounted
    # where a successful traversal from <eval_dir>/audio/../../etc would have written
    assert not (root.parent / "etc" / "0.wav").exists()
    assert not (root / "etc" / "0.wav").exists()
    assert not any((root / "audio").rglob("*.wav")) if (root / "audio").exists() else True


def test_ack_alert():
    c = TestClient(main.app)
    c.post("/api/demo/reset")
    v = "ack-visit"
    c.post("/api/sim/tool", json={"visit_id": v, "name": "get_beneficiary_history", "args": {"query": "4471"}})
    c.post("/api/sim/tool", json={"visit_id": v, "name": "update_visit", "args": {"danger_signs": ["convulsions"]}})
    alert = c.get("/api/dashboard").json()["alerts"][0]
    assert alert["severity"] == "emergency" and alert["status"] == "open"
    r = c.post(f"/api/alerts/{alert['id']}/ack")
    assert r.json()["status"] == "acknowledged"
    assert c.post("/api/alerts/nope/ack").status_code == 404
