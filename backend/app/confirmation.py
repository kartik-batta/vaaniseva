"""Revision-bound, fail-closed confirmation for the synthetic-data prototype."""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable


def normalize(text: str) -> str:
    # Preserve decimal values and normalize Unicode digits, case and punctuation.
    text = unicodedata.normalize("NFKC", str(text)).casefold()
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    return " ".join(re.findall(r"\d+(?:\.\d+)?|[^\W\d_]+", text))


def identity_matches(records: Iterable[dict], text: str, require_both: bool = False) -> list[dict]:
    q = normalize(text)
    tokens = set(q.split())
    names, cards = [], []
    for b in records:
        # The unique first name and registered aliases are supported, not arbitrary substrings.
        aliases = [b["name"], b["name"].split()[0], *b.get("aliases", [])]
        if any(f" {normalize(a)} " in f" {q} " for a in aliases if normalize(a)):
            names.append(b)
        if str(b["mcp_card"]) in tokens:
            cards.append(b)
    if names and cards:
        if len(names) == len(cards) == 1 and names[0]["id"] == cards[0]["id"]:
            return names
        # Conflicting identities are not resolved by trusting the card or the first match.
        return [] if require_both else list({b["id"]: b for b in names + cards}.values())
    if require_both:
        return []
    return names or cards


def identity_conflict(beneficiary: dict, query: str, observed: str) -> bool:
    expected = str(beneficiary["mcp_card"])
    query_numbers = re.findall(r"\b\d+\b", normalize(query))
    spoken_cards = re.findall(r"\bmcp(?: card)?(?: number)? (\d+)\b", normalize(observed))
    return any(number != expected for number in query_numbers + spoken_cards)


def permission_key(text: str) -> str:
    """Exact command comparison, preserving Indic vowel/negation marks."""
    value = unicodedata.normalize("NFKC", str(text)).casefold()
    if any(ch in value for ch in ("?", "？", "؟")):
        return ""
    # Punctuation separates words, not letters or combining marks.
    return " ".join("".join(
        ch if unicodedata.category(ch)[0] in {"L", "M", "N"} else " "
        for ch in value
    ).split())


def spoken_confirmation(text: str) -> bool:
    # Exact explicit commands only; no substring or fuzzy matching.
    return permission_key(text) in {
        permission_key(command) for command in (
            "confirm save", "yes save", "yes save it", "haan save karo", "han save karo",
            "haan sahi hai save karo", "haan sab sahi hai save karo", "theek hai save karo",
            "haan theek hai save karo", "haan thik hai save karo", "han sahi hai save karo",
            "हाँ सेव करो", "हां सेव करो", "हाँ सही है सेव करो", "हां सही है सेव करो",
            "हाँ ठीक है सेव करो", "हां ठीक है सेव करो",
            "हाँ सेव कर दो", "हाँ सही है सेव कर दो",
            "aamaa save pannunga", "aama save pannunga", "aamaa sari save pannunga",
            "aama sari save pannunga", "sari save pannunga",
            "ஆமாம் சேவ் பண்ணுங்க", "சரி சேவ் பண்ணுங்க", "ஆமாம் சரி சேவ் பண்ணுங்க",
        )
    }


def explicit_negative_screening(text: str, visit_type: str) -> bool:
    """Conservative whole-utterance allowlist; ambiguity requires a fresh answer.

    Use Unicode normalization without stripping Indic combining marks. Do not
    match substrings, generic yes/no, or "no other signs" after a positive sign.
    """
    def key(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).casefold()
        return " ".join(value.strip().rstrip(".!।").split())

    phrases = {
        "no danger signs", "no danger signs present", "there are no danger signs",
        "koi danger sign nahi", "koi danger signs nahi", "koi danger sign nahi hai",
        "koi danger signs nahi hain", "koi bhi danger sign nahi hai",
        "कोई डेंजर साइन नहीं है", "कोई डेंजर साइन नहीं", "कोई खतरे के लक्षण नहीं हैं",
        "कोई डेंजर साइन्स नहीं हैं", "कोई डेंजर साइन नहीं हैं",
    }
    if visit_type == "hbnc":
        phrases.update({"no newborn danger signs", "baby has no danger signs",
                        "danger signs edhuvum illa", "danger signs ethuvum illai",
                        "ஆபத்து அறிகுறிகள் எதுவும் இல்லை"})
    normalized = key(text)
    if visit_type == "hbnc":
        # "vera" (other) is ambiguous alone. Recognize it only following a
        # tightly scoped, affirmative feeding/measurement report.
        newborn_report = (
            r"baby(?:-ku| ku) (?:ezhu|\d+) naal aachu[,.;]?\s*"
            r"weight \d+(?:\.\d+)? grams?[,.;]?\s*"
            r"temperature \d+(?:\.\d+)?[,.;]?\s*"
            r"breastfeeding nalla irukku[.!।]\s*"
            r"vera danger signs? illa(?:i)?"
        )
        if re.fullmatch(newborn_report, normalized):
            return True
    if normalized in phrases:
        return True
    # Accept a final explicit negative sentence only after a restricted
    # measurement-only prefix; never match a negative substring in symptoms.
    parts = re.split(r"[.!।]\s+", normalized)
    if len(parts) < 2 or parts[-1] not in phrases:
        return False
    prefix = " ".join(parts[:-1])
    if "?" in prefix:
        return False
    allowed = set("""bp hb weight wazan vajan kilo kg grams g by mmhg
        mahina hafte hafta chautha paanchwa saatwa saatva chal raha hai
        gyaarah gyarah point paanch chhe aath chauntees saath saat
        chhappan ifa goli di tablets pregnancy weeks age days temperature
        baby ku naal aachu ezhu breastfeeding nalla irukku
        बीपी एचबी वजन वज़न किलो महीना चौथा पांचवा पाँचवाँ सातवां सातवाँ
        चल रहा है हफ्ते सप्ताह आयरन गोली दी तापमान""".split())
    # Preserve Indic combining marks when checking the vocabulary.
    words = re.findall(r"[\w\u0900-\u097f]+", prefix)
    return bool(words) and all(w.isdecimal() or w in allowed for w in words)


def transport_confirmation(text: str) -> bool:
    # Separate permission for a simulated transport request, never a generic yes.
    return normalize(text) in {
        "confirm 102 transport", "request 102 transport", "haan 102 ambulance bulao abhi",
        "haan 102 ambulance bulao", "102 ambulance bulao", "aamaa 102 ambulance koopidunga",
        normalize("हाँ 102 एम्बुलेंस बुलाओ"), normalize("102 ஆம்புலன்ஸ் அழைக்கவும்"),
    }


def valid_field(schema: Any, value: Any) -> bool:
    t = str(schema.type).split(".")[-1]
    if t in {"NUMBER", "INTEGER"}:
        try:
            return (type(value) in {int, float} and math.isfinite(value)
                    and (t != "INTEGER" or float(value).is_integer()))
        except OverflowError:
            return False
    if t == "BOOLEAN":
        return type(value) is bool
    if t == "STRING":
        return isinstance(value, str) and len(value) <= 1000 and (not schema.enum or value in schema.enum)
    if t == "ARRAY":
        return isinstance(value, list) and len(value) <= 30 and all(valid_field(schema.items, v) for v in value)
    return False


def display_value(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(x).replace("_", " ") for x in value) or "none"
    if isinstance(value, float):
        return str(value).removesuffix(".0")
    return str(value)


@dataclass
class Confirmation:
    revision_number: int = 0
    phase: str = "draft"
    revision: str = ""
    expected: str = ""
    observed: str = ""
    audio_seen: bool = False

    def invalidate(self) -> None:
        self.phase = "draft"
        self.revision = self.expected = self.observed = ""
        self.audio_seen = False

    def begin(self, revision: str, beneficiary: dict, visit_type: str, draft: dict) -> None:
        self.invalidate()
        self.revision = revision
        self.phase = "readback"
        labels = {"gestational_weeks": "pregnancy weeks", "bp_systolic": "systolic BP",
                  "bp_diastolic": "diastolic BP", "hb_g_dl": "Hb grams per deciliter",
                  "weight_kg": "weight kg", "newborn_weight_g": "baby weight grams",
                  "temperature_c": "temperature Celsius"}
        fields = [f"{labels.get(k, k.replace('_', ' '))} {display_value(v)}"
                  for k, v in sorted(draft.items()) if k != "beneficiary_id"]
        self.expected = (f"{beneficiary['name']}, MCP {beneficiary['mcp_card']}, {visit_type}. "
                         + "; ".join(fields) + ". Say confirm save or haan save karo.")

    def observe(self, text: str) -> None:
        if self.phase == "readback":
            self.observed += text

    def complete_turn(self) -> None:
        if self.phase == "readback" and self.audio_seen and normalize(self.observed) == normalize(self.expected):
            self.phase = "awaiting_confirmation"
        else:
            self.invalidate()
