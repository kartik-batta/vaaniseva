import pytest

from app.store import Store
from app.tools import ToolRouter
from safety_helpers import identify, complete_readback


@pytest.fixture
def router(tmp_path):
    return ToolRouter(Store(tmp_path), visit_id="v-test")


async def fill_priya(router):
    r = await identify(router)
    assert r["ok"] and r["visit_type"] == "anc" and r["previous_visits"]
    return await router.call("update_visit", {"gestational_weeks": 28, "bp_systolic": 140, "bp_diastolic": 90,
                                              "hb_g_dl": 7.2, "oedema": True, "danger_signs": ["severe_headache"]})


async def test_update_reports_missing_weight_then_completes(router):
    r = await fill_priya(router)
    assert r["missing_fields"] == ["weight_kg"] and not r["complete"]
    r = await router.call("update_visit", {"weight_kg": 56})
    assert r["complete"] and r["risk_level"] == "high"


async def test_save_requires_spoken_confirmation(router):
    await fill_priya(router)
    await router.call("update_visit", {"weight_kg": 56})
    r = await router.call("save_visit", {"confirmed": True})
    assert not r["ok"], "model claimed confirmation but ASHA said nothing"
    await complete_readback(router)
    router.on_user_text("haan, save karo")
    r = await router.call("save_visit", {"confirmed": True})
    assert r["ok"] and r["saved"] and r["fhir_resources"] >= 5


async def test_negation_after_yes_blocks_save(router):
    await fill_priya(router)
    await router.call("update_visit", {"weight_kg": 56})
    await complete_readback(router)
    router.on_user_text("haan save karo... nahi ruko")
    r = await router.call("save_visit", {"confirmed": True})
    assert not r["ok"]


async def test_correction_resets_confirmation(router):
    await fill_priya(router)
    await router.call("update_visit", {"weight_kg": 56})
    await complete_readback(router)
    router.on_user_text("haan save karo")
    await router.call("update_visit", {"bp_systolic": 150, "bp_diastolic": 100})
    r = await router.call("save_visit", {"confirmed": True})
    assert not r["ok"], "a correction must require a fresh confirmation"
    await complete_readback(router)
    router.on_user_text("theek hai save karo")
    r = await router.call("save_visit", {"confirmed": True})
    assert r["ok"]
    assert router.saved_visit["slots"]["bp_systolic"] == 150


async def test_devanagari_and_tamil_confirmations(tmp_path):
    for word in ("हाँ सेव करो", "சரி சேவ் பண்ணுங்க"):
        router = ToolRouter(Store(tmp_path), visit_id=f"v-{word}")
        await fill_priya(router)
        await router.call("update_visit", {"weight_kg": 56})
        await complete_readback(router)
        router.on_user_text(word)
        assert (await router.call("save_visit", {"confirmed": True}))["ok"]


async def test_referral_sms_and_alerts_after_save(router):
    await fill_priya(router)
    await router.call("update_visit", {"weight_kg": 56})
    await complete_readback(router)
    router.on_user_text("haan save karo")
    await router.call("save_visit", {"confirmed": True})
    r = await router.call("book_referral", {"facility": "PHC", "urgency": "today", "reason": "High BP"})
    assert r["ok"] and r["appointment"].startswith("Appointment/")
    r = await router.call("notify_beneficiary", {"message_type": "referral"})
    assert r["ok"]
    store = router.store
    assert any(o["channel"] == "sms" for o in store.outbox)
    assert any(a["severity"] == "high" for a in store.alerts)
    assert store.incentives and store.dashboard()["high_risk_queue"]


async def test_actions_refused_before_save(router):
    await fill_priya(router)
    r = await router.call("book_referral", {"facility": "PHC", "urgency": "today", "reason": "x"})
    assert not r["ok"]


async def test_emergency_auto_alerts_anm_and_allows_transport(router):
    await identify(router)
    await router.call("update_visit", {"danger_signs": ["vaginal_bleeding"]})
    assert any(a["severity"] == "emergency" for a in router.store.alerts)
    assert not (await router.call("request_transport", {"reason": "Bleeding"}))["ok"]
    router.on_user_text("confirm 102 transport")
    r = await router.call("request_transport", {"reason": "Bleeding"})
    assert r["ok"] and any(o["channel"] == "102" for o in router.store.outbox)


async def test_transport_refused_without_risk(router):
    await identify(router, "Meena Kumari", "5102")
    r = await router.call("request_transport", {"reason": "none"})
    assert not r["ok"]


async def test_duplicate_calls_are_deduplicated(router):
    await identify(router)
    await router.call("update_visit", {"weight_kg": 56})
    r = await router.call("update_visit", {"weight_kg": 56})
    assert r.get("deduplicated")


async def test_unknown_beneficiary_and_bad_args(router):
    r = await router.call("get_beneficiary_history", {"query": "Nobody"})
    assert not r["ok"]
    r = await router.call("book_referral", {"bogus": 1})
    assert not r["ok"] and "bad arguments" in r["error"]
