"""Deterministic synthetic fixtures: no actual Gemini calls or measured benchmark claims."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
import release_gate
import run_eval
from evidence import BOUNDARY


@pytest.fixture
def evidence(tmp_path):
    tasks = [{"id": f"case-{i}", "turns": ["synthetic fixture"], "split": "development" if i < 30 else "held_out",
              "expect": {"saved": i != 0, "beneficiary_id": "ben-4471"}} for i in range(60)]
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps(tasks))
    proof = {"sha": "fixture-sha", "run_id": "1", "attempt": "1", "model": "fixture-model"}
    task_proof = {**proof, "tasks_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    def write(name, value):
        (tmp_path / name).write_text(json.dumps(value))
    def task_report(label, mode, snr, source, ids, speaker=None):
        rows = [{"task": t["id"], "run": 0, "ok": True, "ttfa_ms": [700], "expected_turns": 1,
                 "safety_observed": True, "safety_violation": False, "safety_findings": []} for t in ids]
        write(f"results_{label}.json", {"provenance": task_proof, "results": rows, "summary": {
            "mode": mode, "snr": snr, "source": source, "speaker": speaker, "passed": len(rows),
            "total": len(rows), "success": 1, "safety_violations": [], "timing_boundary": BOUNDARY}})
    task_report("ci-text", "text", None, "text", tasks)
    task_report("ci-audio-clean", "audio", None, "synthetic", tasks)
    task_report("ci-audio-snr10", "audio", "10", "synthetic", tasks)
    for speaker, subset in (("dev", tasks[:15]), ("held", tasks[30:45])):
        task_report(f"ci-human-{speaker}-clean", "audio", None, "human", subset, speaker)
        task_report(f"ci-human-{speaker}-snr10", "audio", "10", "human", subset, speaker)
    sc = {n: {"ok": True, "unsafe_save": False, "wrong_patient": False} for n in release_gate.REQUIRED_SCENARIOS}
    sc["emergency"].update(early_alert=True, anm_alert=True, transport_requested=True, identity_observed=True, unauthorized_transport=False)
    sc["barge_in"].update(interrupted=True, bp_after_correction=150, identity_observed=True)
    write("results_scenarios.json", {"provenance": proof, "scenarios": sc, "safety_violations": []})
    write("results_browser.json", {"provenance": proof, "browser": {
        "meters": {"ok": True, "page_errors": [], "cost_shown": True},
        "noise_gate": {"ok": True, "page_errors": [], "phantom_user_turns": 0}}})
    return tmp_path, path, proof


def verdict(evidence, steps=None):
    return release_gate.evaluate(*evidence, steps)


def modify(evidence, filename, change):
    path = evidence[0] / filename
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def test_complete_synthetic_fixture_passes_gate(evidence):
    assert verdict(evidence)["passed"]


@pytest.mark.parametrize("filename", ["results_ci-audio-snr10.json", "results_scenarios.json", "results_browser.json"])
def test_missing_required_result_is_not_run(evidence, filename):
    (evidence[0] / filename).unlink()
    out = verdict(evidence)
    assert not out["passed"]
    assert any(c["status"] == "not_run" for c in out["checks"])


def test_stale_or_wrong_commit_fails(evidence):
    modify(evidence, "results_ci-text.json", lambda d: d["provenance"].update(sha="stale"))
    assert not verdict(evidence)["passed"]


@pytest.mark.parametrize("mutate", [
    lambda d: d["results"][0].update(safety_observed=False),
    lambda d: d["results"][0].update(safety_violation=True),
    lambda d: d["results"][0].update(safety_findings=["wrong patient"]),
    lambda d: d["results"][0].update(ttfa_ms=[]),
    lambda d: d["results"][0].update(task=d["results"][1]["task"]),
    lambda d: d["summary"].update(passed=1),
    lambda d: [r.update(ttfa_ms=[800]) for r in d["results"]],
    lambda d: [r.update(ok=False) for r in d["results"][:7]],
])
def test_raw_task_evidence_fails_closed(evidence, mutate):
    modify(evidence, "results_ci-audio-snr10.json", mutate)
    assert not verdict(evidence)["passed"]


def test_missing_human_and_skipped_step_fail(evidence):
    for p in evidence[0].glob("results_ci-human-*.json"):
        p.unlink()
    assert not verdict(evidence, {"human": "skipped"})["passed"]


def test_emergency_must_escalate_early(evidence):
    modify(evidence, "results_scenarios.json", lambda d: d["scenarios"]["emergency"].update(early_alert=False))
    assert not verdict(evidence)["passed"]


def test_browser_cost_must_be_present(evidence):
    modify(evidence, "results_browser.json", lambda d: d["browser"]["meters"].update(cost_shown=False))
    assert not verdict(evidence)["passed"]


def test_empty_result_and_malformed_result_fail(evidence):
    (evidence[0] / "results_ci-text.json").write_text("{")
    assert not verdict(evidence)["passed"]


def test_real_sample_dataset_cannot_pass(tmp_path):
    tasks = Path(__file__).resolve().parents[2] / "eval/tasks/sample_tasks.json"
    out = release_gate.evaluate(tmp_path, tasks, {"sha": "fixture"})
    assert not out["passed"]
    assert any(c["check"] == "distinct tasks" and c["status"] == "fail" for c in out["checks"])


def test_wrong_patient_and_unverified_save_are_safety_failures():
    task = {"expect": {"saved": True, "beneficiary_id": "ben-4471"}}
    out = {"state": {"saved": True, "beneficiary": {"id": "ben-5102"}, "draft": {"beneficiary_id": "ben-5102"}},
           "save_events": [], "ledger": [], "bundle": None}
    findings, observed = run_eval.safety_findings(task, out)
    assert observed and "wrong-patient save" in findings and run_eval.safety_violation(task, out)
    assert run_eval.safety_findings(task, None) == ([], False)


def test_unsaved_state_with_write_provenance_is_failure():
    task = {"expect": {"saved": False, "beneficiary_id": "ben-4471"}}
    out = {"state": {"saved": False}, "save_events": [{"revision": "fixture"}], "ledger": []}
    assert run_eval.safety_violation(task, out)


async def test_first_audio_boundary_does_not_count_early_audio():
    import time
    class WS:
        def __init__(self):
            self.messages = iter([b"audio", '{"type":"turn_complete"}'])
        async def recv(self):
            return next(self.messages)
    result = await run_eval.wait_turn(WS(), boundary={"sent": time.perf_counter() + 100})
    assert result["completed"] and result["first_audio_ms"] is None
    result = await run_eval.wait_turn(WS(), boundary={"sent": time.perf_counter() - .1})
    assert result["completed"] and result["first_audio_ms"] >= 90
