import io
import json
import wave
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import Settings
from app.live_bridge import build_config
from app.offline import OfflineNotes, extraction_schema
from app.store import Store
from app.tools import ToolRouter
from safety_helpers import identify, complete_readback


def wav_bytes():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


def fake_generate(payload, calls=None):
    async def generate(**kw):
        if calls is not None:
            calls.append(kw)
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(text=json.dumps(payload))
    return generate


PRIYA = {"transcript": "Priya Devi, MCP 4471, BP 150 by 100, no danger signs ...", "beneficiary_query": "4471", "visit_type": "anc",
         "gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100, "hb_g_dl": 7.2, "weight_kg": 56,
         "oedema": True, "danger_signs": []}


@pytest.fixture
def notes(tmp_path):
    store = Store(tmp_path)
    routers = {}

    def get_router(v, a):
        return routers.setdefault(v, ToolRouter(store, asha_id=a, visit_id=v))

    def make(payload, calls=None):
        return OfflineNotes(store, Settings(api_key="x", data_dir=tmp_path), get_router, fake_generate(payload, calls))
    return make, store, tmp_path


async def test_offline_note_becomes_draft_then_saves_only_after_tap(notes):
    make, store, root = notes
    calls = []
    on = make(PRIYA, calls)
    note = await on.ingest(wav_bytes(), "asha-1", "2026-12-06T08:00:00+05:30")
    assert note["status"] == "needs_review" and note["visit"]["risk_level"] == "high"
    assert not store.visits, "nothing saved before the ASHA confirms"
    assert calls[0]["config"].response_mime_type == "application/json"
    out = await on.confirm(note["id"], "asha-1", note["visit"]["draft_revision"])
    assert out["result"]["ok"] and out["note"]["status"] == "saved"
    assert store.visits[0]["confirmed_via"].startswith("screen tap")
    assert not (root / "offline" / f"{note['id']}.wav").exists(), "raw audio deleted after confirmation"


async def test_incomplete_offline_note_cannot_be_saved_and_leaves_no_standing_confirmation(notes):
    make, store, _ = notes
    on = make({"transcript": "Meena 5102, BP 110 by 70", "beneficiary_query": "5102", "bp_systolic": 110,
               "bp_diastolic": 70})
    note = await on.ingest(wav_bytes(), "asha-1", None)
    assert note["visit"]["missing_fields"]
    out = await on.confirm(note["id"], "asha-1", note["visit"]["draft_revision"])
    assert not out["result"]["ok"] and not store.visits
    router = on.get_router(note["visit_id"], "asha-1")
    assert router.tap_confirmed_by is None
    await router.call("update_visit", {"gestational_weeks": 20, "hb_g_dl": 11.2, "weight_kg": 50})
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]


async def test_failed_extraction_and_unknown_beneficiary_are_kept_as_failed(notes):
    make, _, _ = notes
    assert (await make(RuntimeError("quota")).ingest(wav_bytes(), "a", None))["status"] == "failed"
    note = await make({"transcript": "x", "beneficiary_query": "Nobody"}).ingest(wav_bytes(), "a", None)
    assert note["status"] == "failed" and "No beneficiary" in note["error"]


def test_extraction_schema_reuses_tool_fields():
    schema = extraction_schema()
    props = schema.properties
    assert {"bp_systolic", "newborn_danger_signs", "transcript", "beneficiary_query"} <= set(props)
    # live CI showed optional keys being skipped: every key is required, visit fields nullable
    assert set(schema.required) == set(props)
    assert props["hb_g_dl"].nullable and not props["transcript"].nullable


async def test_null_fields_from_model_are_ignored(notes):
    make, store, _ = notes
    payload = {k: None for k in extraction_schema().properties}
    payload.update(PRIYA)
    note = await make(payload).ingest(wav_bytes(), "asha-1", None)
    assert note["status"] == "needs_review" and note["visit"]["complete"]


def test_follow_up_endpoint_blocks_save():
    c = TestClient(main.app)
    c.post("/api/demo/reset")
    c.post("/api/sim/tool", json={"visit_id": "fu", "name": "get_beneficiary_history", "args": {"query": "Rekha Kumari MCP 3820"}, "user_text": "Rekha Kumari MCP 3820"})
    assert c.post("/api/visits/fu/tools/save_visit", json={"confirmed": True}).status_code == 400
    r = c.post("/api/visits/fu/tools/escalate_to_anm", json={"reason": "check"})
    assert r.status_code == 200 and r.json()["result"]["ok"]
    assert c.post("/api/visits/nope/tools/escalate_to_anm", json={"reason": "x"}).status_code == 404


async def test_tanglish_newborn_visit_saves_with_tamil_confirmation(tmp_path):
    router = ToolRouter(Store(tmp_path), visit_id="hbnc-1")
    r = await identify(router, "Lakshmi", "7730")
    assert r["visit_type"] == "hbnc"
    r = await router.call("update_visit", {"newborn_age_days": 7, "newborn_weight_g": 2400, "temperature_c": 36.9,
                                           "breastfeeding_ok": True, "newborn_danger_signs": []})
    assert r["complete"] and r["risk_level"] == "moderate"
    await complete_readback(router)
    router.on_user_text("aamaa, sari, save pannunga")
    assert (await router.call("save_visit", {"confirmed": True}))["ok"]
    targets = {o["target"] for o in router.store.outbox if o["channel"] == "register"}
    assert targets == {"RCH/ANMOL", "U-WIN"}


async def test_tamil_refusal_blocks_save(tmp_path):
    router = ToolRouter(Store(tmp_path), visit_id="hbnc-2")
    await identify(router, "Lakshmi", "7730")
    await router.call("update_visit", {"newborn_age_days": 7, "newborn_weight_g": 2400, "temperature_c": 36.9,
                                       "breastfeeding_ok": True, "newborn_danger_signs": []})
    await complete_readback(router)
    router.on_user_text("sari... illa, wait")
    assert not (await router.call("save_visit", {"confirmed": True}))["ok"]


def test_live_language_is_configurable():
    cfg = build_config(replace(Settings(api_key="x"), language_code="ta-IN"))
    assert cfg.speech_config.language_code == "ta-IN"


async def test_edit_invalidates_old_revision_and_cannot_save(notes):
    make, store, _ = notes
    on = make(PRIYA)
    note = await on.ingest(wav_bytes(), "asha-1", None)
    old = note["visit"]["draft_revision"]
    edited = await on.edit(note["id"], "asha-1", old, {"weight_kg": 60})
    assert edited["result"]["ok"] and not store.visits
    new = edited["note"]["visit"]["draft_revision"]
    assert new != old and edited["note"]["visit"]["draft"]["weight_kg"] == 60
    assert not (await on.confirm(note["id"], "asha-1", old))["result"]["ok"]
    assert not (await on.edit(note["id"], "asha-1", old, {"weight_kg": 61}))["result"]["ok"]
    assert (await on.confirm(note["id"], "asha-1", new))["result"]["ok"]
    assert store.visits[0]["slots"]["weight_kg"] == 60
    assert not (await on.edit(note["id"], "asha-1", new, {"weight_kg": 62}))["result"]["ok"]


async def test_edit_blocks_wrong_identity_type_and_null(notes):
    make, store, _ = notes
    on = make(PRIYA)
    n = await on.ingest(wav_bytes(), "asha-1", None)
    rev = n["visit"]["draft_revision"]
    for fields in ({"beneficiary_id":"ben-5102"}, {"visit_type":"hbnc"}, {"newborn_weight_g":2500},
                   {"weight_kg":None}, {"weight_kg":"60"}, {"danger_signs":["invented"]}):
        assert not (await on.edit(n["id"],"asha-1",rev,fields))["result"]["ok"]
    assert not store.visits


async def test_edit_fills_missing_screen_only_with_explicit_value(notes):
    make, store, _ = notes
    payload = {k:v for k,v in PRIYA.items() if k != "danger_signs"}
    on = make(payload)
    n = await on.ingest(wav_bytes(),"asha-1",None)
    assert not n["visit"]["complete"]
    result = await on.edit(n["id"],"asha-1",n["visit"]["draft_revision"],{"danger_signs":["vaginal_bleeding"]})
    assert result["result"]["ok"] and result["note"]["visit"]["complete"]
    assert result["note"]["visit"]["risk_level"] == "emergency"
    assert store.alerts and not store.visits
