"""Structural release packet tests; fixtures are not actual release evidence."""
import copy
import json
import sys
from pathlib import Path

from fastapi.testclient import TestClient
from app.main import app

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import release_readiness as rr

SHA = "a" * 40


def fixture_packet():
    url = "https://github.com/kartik-batta/vaaniseva/actions/runs/123"
    return {"schema_version":1,"candidate_sha":SHA,"proposed_tag":"v0.2.0-rc.1","ci_run":url,
            "gates":{g:{"status":"reviewed_pass","candidate_sha":SHA,"reviewer":"fixture",
                        "evidence":url if g=="exact_ci" else "fixture artifact"} for g in rr.GATES}}


def test_template_is_blocked():
    packet = json.loads((ROOT/"release/evidence.example.json").read_text())
    result = rr.evaluate(packet, SHA)
    assert not result["ready_for_human_decision"]
    assert len(result["blockers"]) >= len(rr.GATES)


def test_structural_packet_and_fail_closed():
    p = fixture_packet()
    assert rr.evaluate(p, SHA)["ready_for_human_decision"]
    for change in ("missing","stale","unreviewed","no_evidence","wrong_run"):
        d = copy.deepcopy(p)
        if change == "missing":
            del d["gates"]["clinical_review"]
        elif change == "stale":
            d["gates"]["human_benchmark"]["candidate_sha"] = "b"*40
        elif change == "unreviewed":
            d["gates"]["live_voice_safety"]["status"] = "skipped"
        elif change == "no_evidence":
            d["gates"]["backup_rollback"]["evidence"] = ""
        else:
            d["gates"]["exact_ci"]["evidence"] = "different run"
        assert not rr.evaluate(d, SHA)["ready_for_human_decision"]
    assert not rr.evaluate(p,"b"*40)["ready_for_human_decision"]
    assert not rr.evaluate([], SHA)["ready_for_human_decision"]


def test_health_source_hint_is_optional_and_validated(monkeypatch):
    c = TestClient(app)
    for value,expected in (("",None),("not-a-sha",None),(SHA,SHA)):
        monkeypatch.setenv("APP_BUILD_SHA",value)
        assert c.get("/api/health").json()["build_sha"] == expected
