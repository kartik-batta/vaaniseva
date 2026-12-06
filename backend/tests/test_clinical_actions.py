import pytest

from app import rules, fhir
from app.store import Store
from app.tools import ToolRouter
from safety_helpers import identify, complete_readback


@pytest.fixture
def router(tmp_path):
    return ToolRouter(Store(tmp_path), visit_id="clinical-safety")


async def fill(router, *, high=True, signs=None):
    await identify(router)
    fields = {"gestational_weeks": 28, "bp_systolic": 150 if high else 120,
              "bp_diastolic": 100 if high else 80, "hb_g_dl": 7.2 if high else 11.5,
              "weight_kg": 60}
    if signs is not None:
        fields["danger_signs"] = signs
    return await router.call("update_visit", fields)


async def commit(router):
    await complete_readback(router)
    router.on_user_text("confirm save")
    assert (await router.call("save_visit", {"confirmed": True}))["ok"]


async def referral(router, facility="PHC", urgency="today"):
    return await router.call("book_referral", {"facility": facility, "urgency": urgency, "reason": "model assertion"})


async def transport(router):
    return await router.call("request_transport", {"reason": "model assertion"})


async def test_unknown_danger_signs_are_not_negative(router):
    st = await fill(router, high=False)
    assert st["screening_status"] == "unknown"
    assert "danger_signs" in st["missing_fields"] and not st["complete"]
    assert not (await router.call("begin_readback", {}))["ok"]
    st = await router.call("update_visit", {"danger_signs": []})
    assert st["complete"] and st["screening_status"] == "reported_none"
    assert "oedema" in st["unassessed_fields"]
    await commit(router)
    assert router.saved_visit["ruleset_version"] == rules.RULESET_VERSION
    assert router.saved_visit["ruleset_review_status"] == "clinician_review_pending"


@pytest.mark.parametrize("bad", ["vaginal_bleeding", ["invented"], [None], [{}]])
def test_invalid_danger_signs_cannot_crash_or_mark_complete(bad):
    st = rules.assess({"danger_signs": bad}, "anc")
    assert not st.complete and st.screening_status == "unknown" and st.issues


@pytest.mark.parametrize("value", [True, "120", float("nan"), float("inf"), 10 ** 400])
def test_invalid_numeric_values_rejected(value):
    assert rules.assess({"bp_systolic": value}, "anc").issues


async def test_cross_visit_fields_refused(router):
    await identify(router)
    assert not (await router.call("update_visit", {"newborn_danger_signs": ["not_feeding"]}))["ok"]
    assert "newborn_danger_signs" not in router.draft


async def test_emergency_alert_before_completed_record(router):
    await identify(router)
    st = await router.call("update_visit", {"danger_signs": ["vaginal_bleeding"]})
    assert st["risk_level"] == "emergency" and not st["complete"]
    assert len(router.store.alerts) == 1 and not router.store.visits
    assert not (await transport(router))["ok"]
    assert not router.store.outbox


@pytest.mark.parametrize("phrase", ["haan", "confirm save", "no confirm 102 transport", "confirm 102 transport nahi"])
async def test_transport_needs_action_specific_consent(router, phrase):
    await fill(router, signs=["vaginal_bleeding"])
    router.on_user_text(phrase)
    assert not (await transport(router))["ok"]
    assert not router.store.outbox


async def test_transport_permission_is_revision_bound_and_single_effect(router):
    await fill(router, signs=["vaginal_bleeding"])
    router.on_user_text("confirm 102 transport")
    await router.call("update_visit", {"weight_kg": 61})
    assert not (await transport(router))["ok"]
    router.on_user_text("confirm 102 transport", final=False)
    assert not (await transport(router))["ok"]
    router.on_user_text("", final=True)
    result = await transport(router)
    assert result["ok"] and result["simulated"] and "mock" in result["status"]
    assert (await router.call("request_transport", {"reason": "different reason"}))["ok"]
    assert len([o for o in router.store.outbox if o["channel"] == "102"]) == 1
    assert not router.store.visits
    sr = router.store.fhir.search("ServiceRequest")[0]
    assert sr["intent"] == "proposal" and sr["status"] == "draft"


async def test_transport_consent_expires_at_turn_end(router):
    await fill(router, signs=["vaginal_bleeding"])
    router.on_user_text("confirm 102 transport")
    router.on_turn_complete()
    assert not (await transport(router))["ok"]


async def test_normal_visit_cannot_referral_or_transport(router):
    await identify(router, "Meena Kumari", "5102")
    await router.call("update_visit", {"gestational_weeks": 20, "bp_systolic": 110, "bp_diastolic": 70,
                                       "hb_g_dl": 11.5, "weight_kg": 50, "danger_signs": []})
    await commit(router)
    assert not (await referral(router))["ok"]
    router.on_user_text("confirm 102 transport")
    assert not (await transport(router))["ok"]
    assert not (await router.call("notify_beneficiary", {"message_type": "referral"}))["ok"]
    sms = await router.call("notify_beneficiary", {"message_type": "anc_reminder"})
    assert sms["ok"] and sms["simulated"]


async def test_referral_and_notification_preconditions_and_duplicates(router):
    await fill(router, signs=[])
    await commit(router)
    assert not (await referral(router, facility="not a facility"))["ok"]
    assert not (await referral(router, urgency="routine"))["ok"]
    assert not (await router.call("notify_beneficiary", {"message_type": "referral"}))["ok"]
    assert not (await router.call("notify_beneficiary", {"message_type": "anc_reminder"}))["ok"]
    proposal = await referral(router)
    assert proposal["ok"] and proposal["simulated"]
    assert router.store.fhir.search("Appointment")[0]["status"] == "proposed"
    assert (await referral(router))["ok"]
    assert not (await referral(router, facility="CHC"))["ok"]
    assert len(router.store.fhir.search("Appointment")) == 1
    for args in ({"message_type": "invented"}, {"message_type": "referral", "language": "xx"}):
        assert not (await router.call("notify_beneficiary", args))["ok"]
    sms = await router.call("notify_beneficiary", {"message_type": "referral"})
    assert sms["ok"] and sms["simulated"]
    assert (await router.call("notify_beneficiary", {"message_type": "referral", "language": "ta"}))["ok"]
    outbox = [o for o in router.store.outbox if o["channel"] == "sms"]
    assert len(outbox) == 1 and outbox[0]["status"] == "queued (mock)"
    assert router.store.fhir.search("Communication")[0]["status"] == "preparation"


async def test_emergency_cannot_get_delayed_referral(router):
    await fill(router, signs=["vaginal_bleeding"])
    await commit(router)
    assert not (await referral(router, urgency="within_24h"))["ok"]
    assert (await referral(router))["ok"]
    assert len(router.store.alerts) == 1


async def test_offline_transport_requires_exact_saved_offline_revision(router):
    await fill(router, signs=["vaginal_bleeding"])
    revision = router.revision_token()
    assert not (await router.request_transport_by_tap(revision))["ok"]
    assert (await router.confirm_by_tap("asha-1", revision))["ok"]
    assert not (await router.request_transport_by_tap("stale"))["ok"]
    result = await router.request_transport_by_tap(revision)
    assert result["ok"] and result["simulated"]


def test_mock_fhir_resources_do_not_claim_delivery():
    assert fhir.build_appointment("p", "e", "PHC", "today", "flag")["status"] == "proposed"
    assert fhir.build_transport_request("p", "flag")["intent"] == "proposal"
    communication = fhir.build_communication("p", "demo", "en")
    assert communication["status"] == "preparation" and "sent" not in communication


async def test_interruption_revokes_transport_permission(router):
    await fill(router, signs=["vaginal_bleeding"])
    router.on_user_text("confirm 102 transport")
    router.invalidate_input()
    assert not (await transport(router))["ok"]


async def test_emergency_report_is_not_lost_when_other_field_invalid(router):
    await identify(router)
    result = await router.call("update_visit", {"weight_kg": "bad", "danger_signs": ["vaginal_bleeding"]})
    assert not result["ok"]
    assert len(router.store.alerts) == 1 and router.store.alerts[0]["severity"] == "emergency"
    assert not router.store.visits
