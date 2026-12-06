from app import rules


def anc(**kw):
    base = dict(beneficiary_id="b1", gestational_weeks=28, bp_systolic=120, bp_diastolic=80, hb_g_dl=11.5,
                weight_kg=55, danger_signs=[])
    base.update(kw)
    return base


def codes(a):
    return {f.code for f in a.flags}


def test_normal_visit_has_no_flags_and_is_complete():
    a = rules.assess(anc(), "anc")
    assert a.complete and a.risk_level == "none" and not a.flags


def test_missing_and_out_of_range_fields_are_reported():
    a = rules.assess({"beneficiary_id": "b1", "bp_systolic": 400}, "anc")
    assert "hb_g_dl" in a.missing and "bp_diastolic" in a.missing
    assert any("bp_systolic" in i for i in a.issues)
    assert not a.complete


def test_diastolic_not_below_systolic_is_an_issue():
    a = rules.assess(anc(bp_systolic=90, bp_diastolic=95), "anc")
    assert any("diastolic" in i for i in a.issues)


def test_hypertension_thresholds():
    assert "hypertension" in codes(rules.assess(anc(bp_systolic=142, bp_diastolic=88), "anc"))
    assert "severe_hypertension" in codes(rules.assess(anc(bp_systolic=162, bp_diastolic=100), "anc"))
    assert "hypertension" not in codes(rules.assess(anc(bp_systolic=138, bp_diastolic=88), "anc"))


def test_preeclampsia_signs_escalate_to_emergency_with_severe_bp_and_headache():
    a = rules.assess(anc(bp_systolic=165, bp_diastolic=112, oedema=True, danger_signs=["severe_headache"]), "anc")
    assert a.risk_level == "emergency"
    a2 = rules.assess(anc(bp_systolic=150, bp_diastolic=100, oedema=True), "anc")
    assert "preeclampsia_signs" in codes(a2) and a2.risk_level == "high"


def test_anaemia_levels():
    assert "severe_anaemia" in codes(rules.assess(anc(hb_g_dl=6.5), "anc"))
    a = rules.assess(anc(hb_g_dl=9.0), "anc")
    assert "anaemia" in codes(a) and a.risk_level == "moderate"


def test_bleeding_is_emergency():
    assert rules.assess(anc(danger_signs=["vaginal_bleeding"]), "anc").risk_level == "emergency"


def test_bp_trend_against_history():
    a = rules.assess(anc(bp_systolic=138, bp_diastolic=86), "anc", history=[{"bp_systolic": 116}])
    assert "bp_rising" in codes(a)


def test_newborn_rules():
    base = dict(beneficiary_id="n1", newborn_age_days=5, newborn_weight_g=2700, temperature_c=36.8,
                breastfeeding_ok=True, newborn_danger_signs=[])
    assert rules.assess(base, "hbnc").risk_level == "none"
    assert "fast_breathing" in codes(rules.assess({**base, "resp_rate": 64}, "hbnc"))
    assert "hypothermia" in codes(rules.assess({**base, "temperature_c": 35.0}, "hbnc"))
    assert rules.assess({**base, "newborn_danger_signs": ["not_feeding"]}, "hbnc").risk_level == "emergency"
    assert "low_birth_weight" in codes(rules.assess({**base, "newborn_weight_g": 2300}, "hbnc"))


def test_implausible_weight_names_the_likely_mishearing():
    a = rules.assess(anc(weight_kg=7), "anc")
    assert not a.complete and any("saath = 60" in i for i in a.issues)
