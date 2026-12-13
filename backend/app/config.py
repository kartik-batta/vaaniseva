from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv() -> None:
    """Load KEY=VALUE lines from .env (backend/ or repo root) without overriding real env vars."""
    for candidate in (Path(".env"), Path("../.env")):
        if candidate.is_file():
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.split(" #")[0].strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())
            break


_load_dotenv()

CUSTOM_VOCABULARY = [
    "ASHA", "ANM", "MCP card", "IFA", "TD1", "TD2", "Hb", "haemoglobin", "BP", "ANC", "HBNC", "PHC", "CHC",
    "102", "108", "oedema", "sujan", "pre-eclampsia", "Priya Devi", "Rekha Kumari", "Meena Kumari", "Lakshmi",
    "Rampur", "Sonpur", "Thiruvallur", "PMSMA", "Janani Suraksha Yojana", "calcium", "albendazole",
    # Tamil / Tanglish newborn-care words
    "paal", "kaichal", "valippu", "moochu", "manjal kaamalai", "thoppul", "kuzhandhai", "aamaa", "sari",
    "save pannunga", "danger signs edhuvum illa", "weight", "wazan", "kilo", "saath", "saat", "sattar", "chhappan",
]

LIVE_LANGUAGES = {"hi-IN", "en-IN", "ta-IN", "te-IN", "mr-IN", "bn-IN", "kn-IN", "ml-IN", "gu-IN"}


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    api_key: str | None = field(default_factory=lambda: os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    use_vertex: bool = field(default_factory=lambda: _bool("GOOGLE_GENAI_USE_VERTEXAI"))
    model: str = field(default_factory=lambda: os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live"))
    access_code: str = field(default_factory=lambda: os.getenv("APP_ACCESS_CODE", ""))
    anm_access_code: str = field(default_factory=lambda: os.getenv("APP_ANM_ACCESS_CODE", ""))
    admin_access_code: str = field(default_factory=lambda: os.getenv("APP_ADMIN_ACCESS_CODE", ""))
    local_dev: bool = field(default_factory=lambda: _bool("APP_LOCAL_DEV") and not os.getenv("K_SERVICE"))
    live_diagnostics: bool = field(default_factory=lambda: _bool("LIVE_DIAGNOSTICS"))
    offline_model: str = field(default_factory=lambda: os.getenv("OFFLINE_MODEL", "gemini-flash-latest"))
    voice: str = field(default_factory=lambda: os.getenv("GEMINI_VOICE", "Kore"))
    language_code: str = field(default_factory=lambda: os.getenv("AGENT_LANGUAGE", "hi-IN"))
    thinking_level: str = field(default_factory=lambda: os.getenv("GEMINI_THINKING_LEVEL", ""))  # e.g. MINIMAL
    function_behavior: str = field(default_factory=lambda: os.getenv("FUNCTION_BEHAVIOR", ""))  # NON_BLOCKING
    custom_vocabulary: bool = field(default_factory=lambda: _bool("TRANSCRIPTION_CUSTOM_VOCAB", True))
    start_sensitivity: str = field(default_factory=lambda: os.getenv("VAD_START_SENSITIVITY", "START_SENSITIVITY_LOW"))
    silence_ms: int = field(default_factory=lambda: int(os.getenv("VAD_SILENCE_MS", "600")))
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATA_DIR", "./data")))
    state_backend: str = field(default_factory=lambda: os.getenv("STATE_BACKEND", "memory"))
    firestore_project: str = field(default_factory=lambda: os.getenv("FIRESTORE_PROJECT", ""))
    firestore_database: str = field(default_factory=lambda: os.getenv("FIRESTORE_DATABASE", "(default)"))
    firestore_collection: str = field(default_factory=lambda: os.getenv("FIRESTORE_COLLECTION", "vaaniseva_workspaces_v1"))
    test_sms_enabled: bool = field(default_factory=lambda: _bool("TEST_SMS_ENABLED"))
    test_sms_account: str = field(default_factory=lambda: os.getenv("TEST_SMS_ACCOUNT", ""))
    test_sms_token: str = field(default_factory=lambda: os.getenv("TEST_SMS_TOKEN", ""), repr=False)
    test_sms_sender: str = field(default_factory=lambda: os.getenv("TEST_SMS_SENDER", ""))
    test_sms_recipient: str = field(default_factory=lambda: os.getenv("TEST_SMS_RECIPIENT", ""))
    fhir_backend: str = field(default_factory=lambda: os.getenv("FHIR_BACKEND", "local"))
    fhir_validate_abdm: bool = field(default_factory=lambda: _bool("FHIR_VALIDATE_ABDM"))
    fhir_store_path: str = field(default_factory=lambda: os.getenv("FHIR_STORE_PATH", ""))
    eval_dir: Path = field(default_factory=lambda: Path(os.getenv("EVAL_DIR", "../eval")))
    frontend_dist: Path = field(default_factory=lambda: Path(os.getenv("FRONTEND_DIST", "../frontend/dist")))
    usd_inr: float = field(default_factory=lambda: float(os.getenv("USD_INR", "88")))
    # USD per 1M tokens (Gemini Live list prices; override if they change)
    price_audio_in: float = field(default_factory=lambda: float(os.getenv("PRICE_AUDIO_IN", "3.0")))
    price_text_in: float = field(default_factory=lambda: float(os.getenv("PRICE_TEXT_IN", "0.75")))
    price_audio_out: float = field(default_factory=lambda: float(os.getenv("PRICE_AUDIO_OUT", "12.0")))
    price_text_out: float = field(default_factory=lambda: float(os.getenv("PRICE_TEXT_OUT", "4.5")))


def validate_synthetic_demo(config: Settings, service: str = "", enabled: bool = False) -> None:
    """Fail closed on the isolated service; never permit real external actions."""
    if not enabled and service != "vaaniseva-demo":
        return
    if (service != "vaaniseva-demo" or not enabled or config.state_backend != "memory"
            or config.fhir_backend != "local" or config.fhir_validate_abdm or config.fhir_store_path
            or config.test_sms_enabled or config.test_sms_account or config.test_sms_token
            or config.test_sms_sender or config.test_sms_recipient or config.use_vertex
            or config.local_dev or config.live_diagnostics or not config.api_key
            or len(config.access_code) < 20 or config.anm_access_code or config.admin_access_code):
        raise RuntimeError("Unsafe isolated synthetic demo configuration")


settings = Settings()
validate_synthetic_demo(settings, os.getenv("K_SERVICE", ""), _bool("SYNTHETIC_DEMO_ONLY"))
