"""Regression tests for problems found by the first live CI run."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
import choose_model  # noqa: E402
from app.store import Store  # noqa: E402


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


@pytest.mark.parametrize("query,expected", [
    ("रेखा कुमारी 3820 replacewith रेखा कुमारी or 3820 -> रेखा कुमारी, कार्ड नंबर 3820", "ben-3820"),  # seen live
    ("card number ३८२०", "ben-3820"),          # Devanagari digits
    ("प्रिया देवी", "ben-4471"),
    ("லட்சுமி baby", "ben-7730"),
    ("Lakshmi baby visit, MCP 7730", "ben-7730"),
    ("MCP 44 71 nahi, 4471", "ben-4471"),
    ("meena", "ben-5102"),
])
def test_find_beneficiary_any_script(store, query, expected):
    assert store.find_beneficiary(query)["id"] == expected


@pytest.mark.parametrize("query", ["a", "ab", "Nobody here", "card 9999"])
def test_find_beneficiary_rejects_vague_queries(store, query):
    assert store.find_beneficiary(query) is None


def test_choose_prefers_model_without_phantom_turn():
    results = [
        {"model": "gemini-4-live", "works": True, "noise_only": {"phantom_turn": True}},
        {"model": "gemini-3.8-live", "works": True, "noise_only": {"phantom_turn": False}},
        {"model": "broken", "works": False},
    ]
    assert choose_model.choose(results)[0] == "gemini-3.8-live"
    assert choose_model.choose(results[:1])[0] == "gemini-4-live"
    assert choose_model.choose(results, "gemini-x-live")[0] == "gemini-x-live"
    with pytest.raises(ValueError):
        choose_model.choose(results, "bad name; rm -rf /")
    with pytest.raises(LookupError):
        choose_model.choose([{"model": "x", "works": False}])
