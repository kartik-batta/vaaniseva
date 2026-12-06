import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import live_smoke  # noqa: E402
from app.genai_client import live_models, make_client  # noqa: E402


def test_client_pins_v1beta_by_default(monkeypatch):
    monkeypatch.delenv("GEMINI_API_VERSION", raising=False)
    assert make_client("k")._api_client._http_options.api_version == "v1beta"
    monkeypatch.setenv("GEMINI_API_VERSION", "v1alpha")
    assert make_client("k")._api_client._http_options.api_version == "v1alpha"


def test_live_models_filters_by_bidi_support():
    models = [SimpleNamespace(name="models/gemini-x-live", supported_actions=["bidiGenerateContent", "countTokens"]),
              SimpleNamespace(name="models/gemini-x-flash", supported_actions=["generateContent"]),
              SimpleNamespace(name="models/gemini-y-native-audio", supported_actions=["bidiGenerateContent"])]
    client = SimpleNamespace(models=SimpleNamespace(list=lambda: models))
    assert live_models(client) == ["gemini-x-live", "gemini-y-native-audio"]


def test_preferred_models_come_first():
    got = live_smoke.order_models(["zeta-live", "gemini-3.8-live", "alpha-native-audio", "gemini-4-live"])
    assert got[:2] == ["gemini-4-live", "gemini-3.8-live"] and got[2] == "alpha-native-audio"
