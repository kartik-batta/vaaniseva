from app import fhir


def test_bundle_has_expected_resources_and_codes():
    ben = {"id": "ben-1"}
    slots = {"beneficiary_id": "ben-1", "gestational_weeks": 28, "bp_systolic": 150, "bp_diastolic": 100,
             "hb_g_dl": 7.2, "weight_kg": 56, "oedema": True}
    flags = [{"code": "hypertension", "severity": "high", "message": "High BP", "basis": "BP >= 140/90"}]
    b = fhir.build_visit_bundle(ben, slots, "anc", flags, "asha-1")
    types = [e["resource"]["resourceType"] for e in b["entry"]]
    assert b["type"] == "transaction" and types.count("Encounter") == 1 and types.count("Condition") == 1
    codes = {c["code"] for e in b["entry"] for c in e["resource"].get("code", {}).get("coding", [])}
    assert {"85354-9", "718-7", "29463-7", "49051-6", "267038008"} <= codes
    for e in b["entry"]:
        assert e["request"]["url"].startswith(e["resource"]["resourceType"] + "/")
        if e["resource"]["resourceType"] != "Encounter":
            assert e["resource"]["subject"]["reference"] == "Patient/ben-1"


def test_appointment_priority():
    a = fhir.build_appointment("p", "e", "PHC", "today", "x")
    assert a["priority"] == 1 and a["status"] == "proposed"
