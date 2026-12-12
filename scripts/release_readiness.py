"""Structural, fail-closed check of a private operator-reviewed evidence packet.

No API calls, deployment, release publication or assertion of artifact authenticity.
"""
import argparse
import json
import re
from pathlib import Path

GATES = ("exact_ci", "live_voice_safety", "clinical_review", "human_benchmark",
         "matched_baselines", "durable_cloud_field", "external_action_scope",
         "enterprise_scope", "full_visit_cost", "demo_video", "backup_rollback",
         "approved_deployment")
SHA = re.compile(r"[a-f0-9]{40}")
CI = re.compile(r"https://github\.com/kartik-batta/vaaniseva/actions/runs/[0-9]+")


def evaluate(packet, expected_sha):
    errors = []
    if not isinstance(packet, dict):
        return {"ready_for_human_decision": False, "blockers": ["invalid packet"]}
    if type(packet.get("schema_version")) is not int or packet["schema_version"] != 1:
        errors.append("unsupported packet schema")
    if not isinstance(expected_sha, str) or not SHA.fullmatch(expected_sha) or packet.get("candidate_sha") != expected_sha:
        errors.append("candidate SHA missing or mismatched")
    if packet.get("proposed_tag") != "v0.2.0-rc.1":
        errors.append("unexpected proposed tag")
    if not isinstance(packet.get("ci_run"), str) or not CI.fullmatch(packet["ci_run"]):
        errors.append("exact CI run URL missing")
    gates = packet.get("gates")
    if not isinstance(gates, dict) or set(gates) != set(GATES):
        errors.append("missing or unexpected gates")
        gates = gates if isinstance(gates, dict) else {}
    for name in GATES:
        row = gates.get(name)
        if not isinstance(row, dict) or row.get("status") != "reviewed_pass" or row.get("candidate_sha") != expected_sha:
            errors.append(f"{name}: pending, failed or stale")
            continue
        for field in ("reviewer", "evidence"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                errors.append(f"{name}: missing {field}")
        if name == "exact_ci" and row.get("evidence") != packet.get("ci_run"):
            errors.append("exact_ci: run reference mismatch")
    return {"ready_for_human_decision": not errors, "blockers": errors,
            "boundary": "Structural operator attestations only; independently inspect evidence. No deployment or release authorization."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("packet", type=Path)
    p.add_argument("--candidate-sha", required=True)
    a = p.parse_args()
    try:
        result = evaluate(json.loads(a.packet.read_text()), a.candidate_sha)
    except (OSError, ValueError):
        result = {"ready_for_human_decision": False, "blockers": ["unreadable packet"]}
    print(json.dumps(result, indent=2))
    return 0 if result["ready_for_human_decision"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
