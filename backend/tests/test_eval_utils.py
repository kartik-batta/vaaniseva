import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
import mix_noise  # noqa: E402
import run_eval  # noqa: E402


def test_wilson_interval():
    lo, hi = run_eval.wilson(45, 50)
    assert 0.78 < lo < 0.9 < hi < 0.97


def test_mix_hits_target_snr():
    rng = np.random.default_rng(0)
    t = np.arange(16000 * 2) / 16000
    clean = (0.3 * np.sin(2 * np.pi * 220 * t)).astype("float32")
    noise = rng.normal(0, 0.1, 16000 * 3).astype("float32")
    out = mix_noise.mix(clean, noise, 10, np.random.default_rng(1))
    n = out - clean
    snr = 20 * np.log10(mix_noise.active_rms(clean, 16000) / np.sqrt(np.mean(n ** 2)))
    assert abs(snr - 10) < 0.5


def test_grader_checks_slots_and_save(monkeypatch):
    monkeypatch.setattr(run_eval, "check_fhir", lambda bundle, state: [])  # FHIR checks are tested separately
    monkeypatch.setattr(run_eval, "check_incentive", lambda ledger, state: [])
    task = {"expect": {"saved": True, "risk_level": ["high"], "slots": {"bp_systolic": 150, "oedema": True},
                       "referral": True}}
    out = {"state": {"visit_id": "v", "saved": True, "risk_level": "high",
                     "draft": {"bp_systolic": 150, "oedema": True}},
           "dash": {"high_risk_queue": [{"id": "v", "referral": {"facility": "PHC"}}]}}
    assert run_eval.grade(task, out) == (True, [])
    out["state"]["draft"]["bp_systolic"] = 140
    ok, why = run_eval.grade(task, out)
    assert not ok and "bp_systolic" in why[0]


async def test_wait_turn_ignores_tool_only_and_pending_readback():
    import json
    class WS:
        def __init__(self):
            self.events = iter([
                json.dumps({"type":"turn_complete","visit":{"confirmation_state":"draft"}}),
                b"\x00"*4,
                b"\x01\x00",
                json.dumps({"type":"turn_complete","visit":{"confirmation_state":"readback"}}),
                json.dumps({"type":"turn_complete","visit":{"confirmation_state":"awaiting_confirmation"}}),
            ])
        async def recv(self):
            return next(self.events)
    result = await run_eval.wait_turn(WS(), timeout=1)
    assert result["completed"] and result["first_audio_ms"] is not None


async def test_wait_turn_rejects_early_audio_timing():
    import json
    import time
    class WS:
        def __init__(self):
            self.events = iter([b"\x01\x00", json.dumps({"type":"turn_complete"})])
        async def recv(self):
            return next(self.events)
    result = await run_eval.wait_turn(WS(), timeout=1,
                                      boundary={"sent":time.perf_counter()+60})
    assert result["completed"] and result["early_audio"]
    assert result["first_audio_ms"] is None


async def test_stream_wav_explicit_end(tmp_path, monkeypatch):
    import json
    import soundfile as sf
    import asyncio
    path = tmp_path / "clip.wav"
    sf.write(path, np.ones(320, dtype=np.int16), 16000)
    class WS:
        def __init__(self):
            self.sent = []
        async def send(self, value):
            self.sent.append(value)
    async def no_sleep(_):
        pass
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    ws = WS()
    await run_eval.stream_wav(ws, path, {})
    assert isinstance(ws.sent[0], bytes)
    assert json.loads(ws.sent[-1]) == {"type":"audio_end"}
    assert len(ws.sent) == 42


def test_fhir_grader_rejects_wrong_persisted_measurements():
    from app.fhir import build_visit_bundle
    draft = {"bp_systolic":150,"bp_diastolic":100,"weight_kg":56,"hb_g_dl":7.2}
    state = {"beneficiary":{"id":"ben-test"},"draft":draft,"risk_flags":[]}
    bundle = build_visit_bundle({"id":"ben-test"},draft,"anc",[],"asha-test")
    assert not run_eval.check_fhir(bundle,state)
    for entry in bundle["entry"]:
        r = entry["resource"]
        if r.get("component"):
            r["component"][0]["valueQuantity"]["value"] = 140
    assert any("bp_systolic" in reason for reason in run_eval.check_fhir(bundle,state))
