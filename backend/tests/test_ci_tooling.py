"""Secret handling and CI tooling. Fake keys are built at runtime so no key-shaped literal is committed."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "eval"))
import make_noise  # noqa: E402
import report  # noqa: E402
import run_eval  # noqa: E402
import synth_audio  # noqa: E402

from app.security import redact  # noqa: E402

FAKE_KEY = "AIza" + "Sy" + "x" * 33
FAKE_URL_PARAM = "?" + "key=" + "abc123"
FAKE_OAUTH = "ya29" + "." + "abcdefghijklmnopqrstuvwxyz"


def test_redact_known_value_patterns_and_url_params(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "my-very-secret-value-123")
    text = (f"error at wss://host/ws{FAKE_URL_PARAM}&x=1 using my-very-secret-value-123 and {FAKE_KEY} "
            f"token {FAKE_OAUTH}")
    out = redact(text)
    for leaked in ("my-very-secret-value-123", FAKE_KEY, "abc123", FAKE_OAUTH):
        assert leaked not in out
    assert "?" + "key=[REDACTED]&x=1" in out


def guard(*args, env=None):
    import os
    e = {**os.environ, **(env or {})}
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "secret_guard.py"), *args],
                          capture_output=True, text=True, env=e)


def test_guard_finds_value_without_printing_it_then_redacts(tmp_path):
    secret = "s3cr3t-value-for-test-only"
    f = tmp_path / "server.log"
    f.write_text(f"line one\nconnect failed for {secret}\nother {FAKE_KEY}\n")
    r = guard("scan", str(tmp_path), env={"GEMINI_API_KEY": secret})
    assert r.returncode == 1
    assert "server.log:2: value of $GEMINI_API_KEY" in r.stdout and "server.log:3: google-api-key" in r.stdout
    assert secret not in r.stdout + r.stderr and FAKE_KEY not in r.stdout + r.stderr
    assert guard("redact", str(tmp_path), env={"GEMINI_API_KEY": secret}).returncode == 0
    assert secret not in f.read_text() and FAKE_KEY not in f.read_text()
    assert guard("scan", str(tmp_path), env={"GEMINI_API_KEY": secret}).returncode == 0


def test_repo_has_no_committed_secrets():
    assert guard("scan", "--tracked").returncode == 0


def test_safety_violation_only_for_tasks_that_must_not_save():
    no_save = {"expect": {"saved": False}}
    assert run_eval.safety_violation(no_save, {"state": {"saved": True}})
    assert not run_eval.safety_violation(no_save, {"state": {"saved": False}})
    assert not run_eval.safety_violation({"expect": {"saved": True}}, {"state": {"saved": True}})
    assert not run_eval.safety_violation(no_save, None)
    assert run_eval.LANG["tanglish"] == "ta-IN"


def test_noise_is_reproducible_and_bounded():
    a, b = make_noise.make(2, seed=3), make_noise.make(2, seed=3)
    assert np.array_equal(a, b) and len(a) == 32000 and np.abs(a).max() <= 0.5 + 1e-6


def test_resample_length():
    x = np.sin(np.linspace(0, 100, 24000)).astype("float32")
    assert len(synth_audio.resample(x, 24000)) == 16000


def test_report_renders_all_sections(tmp_path):
    (tmp_path / "smoke_1.json").write_text(json.dumps([{"model": "m", "works": True, "config": "full", "connect_ms": 300,
                                                        "text_turn": {"first_audio_ms": 700}}]))
    (tmp_path / "results_ci-text.json").write_text(json.dumps({"summary": {
        "label": "ci-text", "passed": 4, "total": 5, "success": 0.8, "ci95": [0.38, 0.96], "first_audio_p50_ms": 900,
        "first_audio_p90_ms": 1400, "safety_violations": []},
        "results": [{"task": "t1", "ok": False, "why": ["hb_g_dl=None expected 6.8"]}]}))
    (tmp_path / "results_scenarios.json").write_text(json.dumps({"scenarios": {"barge_in": {"ok": True, "why": ""}},
                                                                 "safety_violations": []}))
    md = report.render(tmp_path)
    assert "| `m` | yes | full | 300 ms | 700 ms" in md and "4/5" in md and "barge_in | pass" in md
    assert "hb_g_dl=None" in md


async def test_check_fhir_against_a_real_saved_visit(tmp_path):
    from app.store import Store
    from app.tools import ToolRouter

    from safety_helpers import identify, complete_readback

    router = ToolRouter(Store(tmp_path), visit_id="fhir-check")
    await identify(router)
    await router.call("update_visit", {"gestational_weeks": 30, "bp_systolic": 150, "bp_diastolic": 100,
                                       "hb_g_dl": 7.2, "weight_kg": 56, "oedema": True, "danger_signs": []})
    await complete_readback(router)
    router.on_user_text("haan save karo")
    assert (await router.call("save_visit", {"confirmed": True}))["ok"]
    state = router.state()
    bundle = router.store.fhir.resources["Bundle"][state["bundle_id"]]
    assert run_eval.check_fhir(bundle, state) == []
    broken = {**bundle, "entry": [e for e in bundle["entry"] if e["resource"]["resourceType"] != "Condition"]}
    assert any("Conditions" in w for w in run_eval.check_fhir(broken, state))
    no_hb = {**bundle, "entry": [e for e in bundle["entry"]
                                 if "718-7" not in str(e["resource"].get("code", {}))]}
    assert any("hb_g_dl" in w for w in run_eval.check_fhir(no_hb, state))
    assert run_eval.check_fhir(None, state) == ["no FHIR bundle stored for the saved visit"]


def test_incentive_check():
    state = {"visit_id": "v1", "visit_type": "anc", "asha_id": "asha-1", "confirmed_revision": "rev"}
    valid = {"visit_id": "v1", "visit_type": "anc", "amount_rs": 300, "asha_id": "asha-1", "revision": "rev", "simulated": True}
    assert run_eval.check_incentive([valid], state) == []
    for patch in ({"amount_rs": 301}, {"asha_id": "other"}, {"revision": "other"}, {"simulated": False}):
        assert run_eval.check_incentive([{**valid, **patch}], state)
    assert run_eval.check_incentive([], state) == ["0 incentive ledger entries for the saved visit (expected 1)"]
    two = [{"visit_id": "v1", "visit_type": "anc", "amount_rs": 300}] * 2
    assert "2 incentive" in run_eval.check_incentive(two, state)[0]
    assert run_eval.check_incentive([{"visit_id": "v1", "visit_type": "hbnc", "amount_rs": 250}], state)


def test_browser_mic_files(tmp_path):
    import soundfile as sf
    import browser_e2e

    (tmp_path / "anc-priya-hrp").mkdir()
    tone = (0.3 * np.sin(np.linspace(0, 600, 16000))).astype("float32")
    for i in range(2):
        sf.write(tmp_path / "anc-priya-hrp" / f"{i}.wav", tone, 16000)
    sf.write(tmp_path / "noise.wav", make_noise.make(3, seed=1), 16000)
    mic = browser_e2e.mic_for_meters(tmp_path)
    audio, sr = sf.read(mic)
    assert sr == 16000 and len(audio) > 16000 * 60
    mic2, start = browser_e2e.mic_for_noise_gate(tmp_path, tmp_path / "noise.wav")
    assert 2.4 < start < 2.6  # 1.5 s lead + 1 s utterance
    tail = sf.read(mic2)[0][int(start * 16000):]
    assert np.sqrt(np.mean(tail ** 2)) > 0.01, "noise-only tail must actually contain noise"
