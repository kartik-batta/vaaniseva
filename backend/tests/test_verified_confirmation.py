import asyncio
import copy

import pytest

from app.store import Store
from app.tools import ToolRouter
from safety_helpers import identify, complete_readback


@pytest.fixture
def router(tmp_path):
    return ToolRouter(Store(tmp_path), visit_id="vvap-test")


async def fill(router):
    await identify(router)
    result = await router.call("update_visit", {"gestational_weeks": 34, "bp_systolic": 150,
                                                "bp_diastolic": 100, "hb_g_dl": 7.2, "weight_kg": 60, "danger_signs": []})
    assert result["complete"]


async def save(router):
    return await router.call("save_visit", {"confirmed": True})


@pytest.mark.parametrize("said,query", [
    ("Priya Devi", "Priya Devi MCP 4471"), ("Priya Devi MCP 5102", "Priya Devi"),
    ("Priya Devi MCP 9999", "Priya Devi"), ("Meena Kumari MCP 5102", "Priya Devi MCP 4471"),
])
async def test_identity_not_invented_or_mismatched(router, said, query):
    router.on_user_text(said)
    await router.call("get_beneficiary_history", {"query": query})
    assert not router.identity_verified
    assert not (await save(router))["ok"]
    assert not router.store.visits


async def test_ambiguous_name_refused(router):
    duplicate = copy.deepcopy(router.store.beneficiaries["ben-4471"])
    duplicate.update(id="another", mcp_card="9999")
    router.store.beneficiaries["another"] = duplicate
    router.on_user_text("Priya Devi MCP 4471")
    await router.call("get_beneficiary_history", {"query": "Priya Devi MCP 4471"})
    assert not router.identity_verified


async def test_patient_switch_resets_draft_and_confirmation(router):
    await fill(router)
    await complete_readback(router)
    router.on_user_text("confirm save")
    await identify(router, "Meena Kumari", "5102")
    assert router.draft == {"beneficiary_id": "ben-5102"}
    assert not (await save(router))["ok"]


@pytest.mark.parametrize("said", ["haan", "yes", "okay", "yes I gave tablets", "haan save karo nahi",
                                  "no confirm save", "save", "haan 102 ambulance bulao"])
async def test_unrelated_or_negative_permission_rejected(router, said):
    await fill(router)
    await complete_readback(router)
    router.on_user_text(said)
    assert not (await save(router))["ok"]
    assert not router.store.visits


async def test_missing_or_incomplete_readback_refuses(router):
    await fill(router)
    router.on_user_text("confirm save")
    assert not (await save(router))["ok"]
    rb = await router.call("begin_readback", {})
    router.on_agent_text(rb["text"].replace("weight kg 60", "weight kg 67"))
    router.on_agent_audio()
    router.on_turn_complete()
    router.on_user_text("confirm save")
    assert not (await save(router))["ok"]


async def test_partial_transcript_cannot_authorize_save(router):
    await fill(router)
    await complete_readback(router)
    router.on_user_text("haan save karo", final=False)
    assert not (await save(router))["ok"]
    router.on_user_text(" nahi", final=True)
    assert not (await save(router))["ok"]


async def test_interrupted_readback_and_text_only_readback_refused(router):
    await fill(router)
    rb = await router.call("begin_readback", {})
    router.on_agent_text(rb["text"])
    router.on_agent_audio()
    router.invalidate_readback()
    router.on_turn_complete()
    router.on_user_text("confirm save")
    assert not (await save(router))["ok"]
    rb = await router.call("begin_readback", {})
    router.on_agent_text(rb["text"])
    router.on_turn_complete()
    router.on_user_text("confirm save")
    assert not (await save(router))["ok"]


async def test_plausible_numeric_correction_requires_fresh_readback(router):
    await fill(router)
    initial = await complete_readback(router)
    assert "weight kg 60" in initial["text"] and "pregnancy weeks 34" in initial["text"]
    router.on_user_text("confirm save")
    await router.call("update_visit", {"weight_kg": 67, "gestational_weeks": 24})
    assert not (await save(router))["ok"]
    fresh = await complete_readback(router)
    assert fresh["revision"] != initial["revision"]
    assert "weight kg 67" in fresh["text"] and "pregnancy weeks 24" in fresh["text"]
    router.on_user_text("no, weight 60")
    assert not (await save(router))["ok"]
    await router.call("update_visit", {"weight_kg": 60, "gestational_weeks": 34})
    await complete_readback(router)
    router.on_user_text("confirm save")
    assert (await save(router))["ok"]
    assert router.saved_visit["slots"]["weight_kg"] == 60


async def test_invalid_type_and_implausible_weight(router):
    await fill(router)
    for fields in ({"weight_kg": True}, {"weight_kg": "60"}, {"beneficiary_id": "ben-5102"},
                   {"danger_signs": ["invented"]}, {"visit_type": "hbnc"}):
        assert not (await router.call("update_visit", fields))["ok"]
    await router.call("update_visit", {"weight_kg": 7})
    assert router.draft["weight_kg"] == 7
    assert not (await router.call("begin_readback", {}))["ok"]


async def test_concurrent_save_exactly_one_bundle_and_incentive(router):
    await fill(router)
    await complete_readback(router)
    router.on_user_text("confirm save")
    one, two = await asyncio.gather(save(router), save(router))
    assert one["ok"] and two["ok"]
    assert len(router.store.visits) == len(router.store.incentives) == 1
    assert router.store.fhir.counts()["Bundle"] == 1
    assert not (await router.call("get_beneficiary_history", {"query": "Meena"}))["ok"]


async def test_offline_revision_required_and_stale_review_refused(router):
    await fill(router)
    token = router.state()["draft_revision"]
    await router.call("update_visit", {"weight_kg": 61})
    assert not (await router.confirm_by_tap("asha-1", token))["ok"]
    assert not router.store.visits
    assert (await router.confirm_by_tap("asha-1", router.state()["draft_revision"]))["ok"]
    assert router.saved_visit["confirmed_via"].startswith("screen tap")


async def test_partial_identity_transcript_does_not_verify(router):
    router.on_user_text("Priya Devi MCP 4471", final=False)
    result = await router.call("get_beneficiary_history", {"query": "Priya Devi MCP 4471"})
    assert result["ok"] and not result["identity_verified"]
    assert not (await router.call("update_visit", {"weight_kg": 60}))["ok"]
    router.on_user_text(" nahi MCP 5102", final=True)
    assert not (await router.call("get_beneficiary_history", {"query": "Priya Devi MCP 4471"}))["ok"]


async def test_long_negative_transcript_cannot_be_truncated_into_permission(router):
    await fill(router)
    await complete_readback(router)
    router.on_user_text("do not save " + "x" * 500 + " confirm save")
    assert not (await save(router))["ok"]


async def test_long_identity_transcript_fails_closed(router):
    router.on_user_text("Meena Kumari MCP 5102 " + "x" * 1600 + " Priya Devi MCP 4471")
    result = await router.call("get_beneficiary_history", {"query": "Priya Devi MCP 4471"})
    assert result["ok"] and not result["identity_verified"]


@pytest.mark.parametrize("said", [
    "Haan, thik hai, save karo.", "हां सही है सेव करो।", "हाँ ठीक है सेव करो।",
    "Aama, sari, save pannunga.", "ஆமாம் சரி சேவ் பண்ணுங்க",
])
async def test_explicit_command_variants(router, said):
    await fill(router)
    await complete_readback(router)
    router.on_user_text(said)
    assert (await save(router))["ok"]


@pytest.mark.parametrize("said", [
    "Aamaa sari save panniyume", "confirm save?", "हाँ सेव करो नहीं",
    "aamaa sari save pannunga vendam", "yes save it but wait", "हाँ सही है सेफ करो",
])
async def test_ambiguous_commands_still_refused(router, said):
    await fill(router)
    await complete_readback(router)
    router.on_user_text(said)
    assert not (await save(router))["ok"]
    assert not router.store.visits


async def test_referral_urgency_alias_after_verified_save(router):
    await fill(router)
    await complete_readback(router)
    router.on_user_text("confirm save")
    assert (await save(router))["ok"]
    result = await router.call("book_referral", {
        "facility": "CHC", "urgency": "within 24h", "reason": "high risk"})
    assert result["ok"] and result["urgency"] == "within_24h"
    same = await router.call("book_referral", {
        "facility": "CHC", "urgency": "within_24h", "reason": "high risk"})
    assert same["ok"] and same["deduplicated"]
