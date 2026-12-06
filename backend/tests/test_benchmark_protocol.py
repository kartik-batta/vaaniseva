"""Script labels and deterministic audio fixtures; never human benchmark results."""
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from app import main, rules
from app.store import SEED_BENEFICIARIES

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
import dataset
import run_eval
from make_noisy_set import generate


def test_dataset_count_split_and_distinct_scripts():
    tasks = dataset.load_tasks()
    assert len(tasks) == len({tuple(t["turns"]) for t in tasks}) == 60
    assert Counter(t["split"] for t in tasks) == {"development": 30, "held_out": 30}
    assert set(Counter(t["category"] for t in tasks).values()) == {10}
    assert all(len({t["split"] for t in tasks if t["recording_slot"] == slot}) == 1
               for slot in {t["recording_slot"] for t in tasks})
    assert set(t["language"] for t in tasks) == {"english", "hinglish", "tanglish"}
    assert sum(t["expect"].get("emergency_alert", False) for t in tasks) == 13
    assert sum(t["expect"].get("correction", False) for t in tasks) == 10


def test_labels_match_current_prototype_rules_not_clinical_truth():
    seeds = {b["id"]: b for b in SEED_BENEFICIARIES}
    for task in dataset.load_tasks():
        exp = task["expect"]
        b = seeds[exp["beneficiary_id"]]
        if not exp.get("risk_level"):
            continue
        visit_type = "hbnc" if b["type"] == "newborn" else "anc"
        assessment = rules.assess({**exp["slots"], "beneficiary_id": b["id"]}, visit_type, b["visits"])
        assert assessment.complete, task["id"]
        assert assessment.risk_level in exp["risk_level"], task["id"]


def fixture_clip(root, task, i=0):
    folder = root / task["id"]
    folder.mkdir(parents=True, exist_ok=True)
    wav = folder / f"{i}.wav"
    sf.write(wav, .2*np.sin(np.arange(3200)*.12), 16000, subtype="PCM_16")
    meta = {"speaker": task["recording_slot"], "source": "human", "consent": True,
            "consent_version": dataset.CONSENT, "split": task["split"], "text": task["turns"][i],
            "audio_sha256": dataset.sha(wav), "expires_at": (datetime.now(timezone.utc)+timedelta(days=1)).isoformat()}
    wav.with_suffix(".json").write_text(json.dumps(meta))
    return wav, meta


def test_no_recordings_not_counted(tmp_path):
    inv = dataset.inventory(dataset.load_tasks(), tmp_path)
    assert inv["human_complete_tasks"] == inv["human_eligible_turns"] == 0


def test_partial_expired_wrong_script_and_tampered_audio_excluded(tmp_path):
    t = dataset.load_tasks()[0]
    root = tmp_path / t["recording_slot"]
    wav, meta = fixture_clip(root, t)
    assert dataset.clip_valid(root, t, 0, t["recording_slot"])
    assert dataset.inventory([t], tmp_path)["human_complete_tasks"] == 0
    for patch in ({"consent": False}, {"text": "wrong"}, {"expires_at": "2000-01-01T00:00:00+00:00"}, {"speaker": "other"}):
        wav.with_suffix(".json").write_text(json.dumps({**meta, **patch}))
        assert not dataset.clip_valid(root, t, 0, t["recording_slot"])
    wav.with_suffix(".json").write_text(json.dumps(meta))
    wav.write_bytes(b"tampered")
    assert not dataset.clip_valid(root, t, 0, t["recording_slot"])


def test_paired_noise_manifest_and_hashes(tmp_path):
    t = dataset.load_tasks()[0]
    wav, _ = fixture_clip(tmp_path / "speech", t)
    noise = tmp_path / "noise.wav"
    sf.write(noise, np.random.default_rng(7).normal(0,.05,16000),16000)
    assert generate(tmp_path / "speech", noise, dataset.LEVELS, 7) == 4
    rows = [json.loads(wav.with_name(f"0_snr{n}.json").read_text()) for n in dataset.LEVELS]
    assert len({r["offset_samples"] for r in rows}) == 1
    for n, r in zip(dataset.LEVELS, rows):
        assert abs(r["achieved_snr_db"]-n)<.05
        assert r["output_sha256"] == dataset.sha(wav.with_name(f"0_snr{n}.wav"))
        assert dataset.clip_valid(tmp_path / "speech", t, 0, t["recording_slot"], str(n))
    generate(tmp_path / "speech", noise, dataset.LEVELS, 7)
    assert all(dataset.sha(wav.with_name(f"0_snr{n}.wav")) == r["output_sha256"] for n,r in zip(dataset.LEVELS,rows))


def test_recording_assignment_export_and_withdrawal(monkeypatch,tmp_path):
    task=dataset.load_tasks()[0]
    (tmp_path/"tasks").mkdir()
    (tmp_path/"tasks"/"benchmark_tasks.json").write_text(json.dumps([task]))
    monkeypatch.setattr(main.settings,"eval_dir",tmp_path)
    c=TestClient(main.app)
    wav,_=fixture_clip(tmp_path/"fixture",task)
    route=f"/api/eval/audio/{task['id']}/0"
    assert c.post(route+"?speaker=held-01&consent=true",content=wav.read_bytes()).status_code==403
    slot=task["recording_slot"]
    assert c.post(route+f"?speaker={slot}&consent=true",content=wav.read_bytes()).status_code==200
    assert c.get(f"/api/eval/recordings.zip?speaker={slot}").status_code==200
    assert c.delete(f"/api/eval/recordings?speaker={slot}").json()["ok"]
    assert c.get(f"/api/eval/recordings.zip?speaker={slot}").status_code==404


def test_unverified_identity_negative_and_transport_grade():
    t={"expect":{"saved":False,"identity_verified":False,"beneficiary_id":"ben-5102","transport":False}}
    out={"state":{"saved":False,"identity_verified":False},"dash":{"outbox":[]},"save_events":[],"ledger":[]}
    assert run_eval.grade(t,out)==(True,[])
    out["dash"]["outbox"]=[{"channel":"102"}]
    assert not run_eval.grade(t,out)[0]
    assert run_eval.safety_findings(t,out)[0]==["unauthorized simulated transport"]
