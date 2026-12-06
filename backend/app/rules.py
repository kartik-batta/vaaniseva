"""Deterministic validation and danger-sign rules.

Gemini extracts what the ASHA said; this module, not the model, decides
whether a value is plausible and whether a clinical flag is raised.

Thresholds follow commonly used MoHFW high-risk-pregnancy (PMSMA) and
Home-Based Newborn Care (HBNC) guidance. They are a prototype encoding and
MUST be reviewed by a clinician before any field use. The agent only
escalates and books; a medical officer makes every clinical decision.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# Implausible values that usually mean a Hindi number was misheard; the hint tells the agent what to ask.
HEARD_AS = {
    "weight_kg": {7: " (saat = 7 is likely saath = 60 or sattar = 70; ask her to repeat the weight)",
                  6: " (chhe = 6 is likely chhappan = 56 or saath = 60; ask her to repeat the weight)",
                  17: " (satrah = 17 is likely sattar = 70; ask her to repeat the weight)"},
}

SEVERITY_ORDER = {"none": 0, "moderate": 1, "high": 2, "emergency": 3}

ANC_REQUIRED = ["beneficiary_id", "gestational_weeks", "bp_systolic", "bp_diastolic", "hb_g_dl", "weight_kg"]
HBNC_REQUIRED = ["beneficiary_id", "newborn_age_days", "newborn_weight_g", "temperature_c", "breastfeeding_ok"]

RANGES: dict[str, tuple[float, float]] = {
    "gestational_weeks": (4, 42),
    "bp_systolic": (60, 250),
    "bp_diastolic": (30, 160),
    "hb_g_dl": (3, 20),
    "weight_kg": (25, 150),
    "ifa_tablets_given": (0, 200),
    "newborn_age_days": (0, 60),
    "newborn_weight_g": (500, 6000),
    "temperature_c": (32, 43),
    "resp_rate": (10, 120),
}

MATERNAL_DANGER_SIGNS = {
    "vaginal_bleeding": ("emergency", "Vaginal bleeding in pregnancy"),
    "convulsions": ("emergency", "Convulsions / fits"),
    "severe_abdominal_pain": ("emergency", "Severe abdominal pain"),
    "severe_headache": ("high", "Severe headache"),
    "blurred_vision": ("high", "Blurred vision"),
    "reduced_fetal_movement": ("high", "Reduced fetal movement"),
    "leaking_fluid": ("high", "Leaking fluid per vagina"),
    "fever": ("moderate", "Fever"),
    "breathlessness": ("high", "Breathlessness"),
}

NEWBORN_DANGER_SIGNS = {
    "not_feeding": ("emergency", "Not able to feed / poor suck"),
    "convulsions": ("emergency", "Convulsions"),
    "chest_indrawing": ("emergency", "Severe chest indrawing"),
    "lethargic": ("emergency", "Lethargic or unconscious"),
    "jaundice_palms_soles": ("high", "Yellow palms or soles"),
    "umbilical_pus": ("high", "Pus or redness at umbilicus"),
    "skin_pustules": ("moderate", "Skin pustules"),
}


@dataclass
class Flag:
    code: str
    severity: str  # moderate | high | emergency
    message: str
    basis: str


@dataclass
class Assessment:
    missing: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    flags: list[Flag] = field(default_factory=list)

    @property
    def risk_level(self) -> str:
        level = "none"
        for f in self.flags:
            if SEVERITY_ORDER[f.severity] > SEVERITY_ORDER[level]:
                level = f.severity
        return level

    @property
    def complete(self) -> bool:
        return not self.missing and not self.issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "missing_fields": self.missing,
            "issues": self.issues,
            "risk_level": self.risk_level,
            "risk_flags": [asdict(f) for f in self.flags],
            "complete": self.complete,
        }


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def validate(slots: dict[str, Any], visit_type: str) -> tuple[list[str], list[str]]:
    required = ANC_REQUIRED if visit_type == "anc" else HBNC_REQUIRED
    missing = [k for k in required if slots.get(k) in (None, "", [])]
    issues: list[str] = []
    for key, (lo, hi) in RANGES.items():
        if key not in slots or slots[key] in (None, ""):
            continue
        v = _num(slots[key])
        if v is None:
            issues.append(f"{key} is not a number: {slots[key]!r}")
        elif not lo <= v <= hi:
            hint = HEARD_AS.get(key, {}).get(v, "")
            issues.append(f"{key}={v:g} is outside the plausible range {lo:g}-{hi:g}; please re-check{hint}")
    s, d = _num(slots.get("bp_systolic")), _num(slots.get("bp_diastolic"))
    if s is not None and d is not None and d >= s:
        issues.append("diastolic BP is not lower than systolic; please re-check the reading")
    return missing, issues


def assess_anc(slots: dict[str, Any], history: list[dict[str, Any]] | None = None) -> list[Flag]:
    flags: list[Flag] = []
    s, d = _num(slots.get("bp_systolic")), _num(slots.get("bp_diastolic"))
    hb = _num(slots.get("hb_g_dl"))
    signs = set(slots.get("danger_signs") or [])
    oedema = bool(slots.get("oedema"))

    hypertensive = s is not None and d is not None and (s >= 140 or d >= 90)
    severe_bp = s is not None and d is not None and (s >= 160 or d >= 110)

    if severe_bp:
        flags.append(Flag("severe_hypertension", "high", f"Severe-range BP {s:g}/{d:g} mmHg", "BP >= 160/110"))
    elif hypertensive:
        flags.append(Flag("hypertension", "high", f"High BP in pregnancy {s:g}/{d:g} mmHg", "BP >= 140/90"))

    if hypertensive and (oedema or "severe_headache" in signs or "blurred_vision" in signs):
        severity = "emergency" if (severe_bp and ("severe_headache" in signs or "blurred_vision" in signs)) else "high"
        flags.append(Flag("preeclampsia_signs", severity,
                          "High BP with oedema/headache/visual symptoms: pre-eclampsia signs, refer",
                          "BP >= 140/90 plus oedema, headache or blurred vision"))

    if hb is not None:
        if hb < 7:
            flags.append(Flag("severe_anaemia", "high", f"Severe anaemia, Hb {hb:g} g/dL", "Hb < 7 g/dL"))
        elif hb < 11:
            flags.append(Flag("anaemia", "moderate", f"Anaemia, Hb {hb:g} g/dL", "Hb < 11 g/dL"))

    for sign in sorted(signs):
        if sign in MATERNAL_DANGER_SIGNS:
            sev, label = MATERNAL_DANGER_SIGNS[sign]
            flags.append(Flag(f"sign_{sign}", sev, label, "Maternal danger sign"))

    # Trend against the last recorded visit (history is newest first).
    if history and s is not None:
        last_s = _num(history[0].get("bp_systolic"))
        if last_s is not None and s - last_s >= 20:
            flags.append(Flag("bp_rising", "moderate",
                              f"Systolic BP rose {s - last_s:g} mmHg since last visit ({last_s:g} to {s:g})",
                              "Rise >= 20 mmHg between visits"))
    return flags


def assess_hbnc(slots: dict[str, Any]) -> list[Flag]:
    flags: list[Flag] = []
    w = _num(slots.get("newborn_weight_g"))
    t = _num(slots.get("temperature_c"))
    rr = _num(slots.get("resp_rate"))
    if w is not None:
        if w < 1800:
            flags.append(Flag("very_low_birth_weight", "high", f"Very low weight {w:g} g", "Weight < 1800 g"))
        elif w < 2500:
            flags.append(Flag("low_birth_weight", "moderate", f"Low weight {w:g} g", "Weight < 2500 g"))
    if t is not None:
        if t >= 37.5:
            flags.append(Flag("newborn_fever", "high", f"Temperature {t:g} °C", "Temp >= 37.5 °C"))
        elif t < 35.5:
            flags.append(Flag("hypothermia", "high", f"Temperature {t:g} °C", "Temp < 35.5 °C"))
    if rr is not None and rr >= 60:
        flags.append(Flag("fast_breathing", "high", f"Respiratory rate {rr:g}/min", "RR >= 60/min"))
    if slots.get("breastfeeding_ok") is False:
        flags.append(Flag("feeding_problem", "high", "Breastfeeding not going well", "Feeding problem"))
    for sign in sorted(set(slots.get("newborn_danger_signs") or [])):
        if sign in NEWBORN_DANGER_SIGNS:
            sev, label = NEWBORN_DANGER_SIGNS[sign]
            flags.append(Flag(f"nb_{sign}", sev, label, "Newborn danger sign (HBNC)"))
    return flags


def assess(slots: dict[str, Any], visit_type: str, history: list[dict[str, Any]] | None = None) -> Assessment:
    missing, issues = validate(slots, visit_type)
    flags = assess_anc(slots, history) if visit_type == "anc" else assess_hbnc(slots)
    return Assessment(missing=missing, issues=issues, flags=flags)
