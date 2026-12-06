"""Plan or explicitly execute matched synthetic-only model comparisons.

The default is a free, read-only plan. No production server, credentials in
artifacts, raw speech or transcript export. Use an isolated approved runner.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import re
import subprocess
import sys
import time
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))

from app.config import Settings
from app.prompt import SYSTEM_INSTRUCTION
from app.tools import declarations
from baseline_protocol import (ARMS, PRIMARY, BUDGET, TIMING, BASELINE_PROMPT, SNR_LEVELS,
                                digest, paths_for, plan, summarize, validate_asr_manifest)
from dataset import TASKS, clip_valid, load_tasks, sha
from run_eval import grade, safety_findings, safety_violation

RATES = ("audio_in", "audio_out", "text_in", "text_out")


def check_rates(path):
    data = json.loads(Path(path).read_text())
    for system, keys in (("live", RATES), ("text", ("text_in", "text_out"))):
        values = data[system]
        if set(values) != set(keys) or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values.values()):
            raise ValueError("explicit nonnegative USD/million token rates required")
    if not data.get("source") or not data.get("as_of"):
        raise ValueError("rate source and date required")
    return data


def git_commit():
    root = HERE.parent
    sha_value = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, text=True)
    if dirty or not re.fullmatch(r"[a-f0-9]{40}", sha_value):
        raise ValueError("clean tracked checkout required for exact-commit comparison")
    if os.getenv("GITHUB_SHA") and os.environ["GITHUB_SHA"] != sha_value:
        raise ValueError("GITHUB_SHA does not match checkout")
    return sha_value


def row_from_result(case, task, arm, out, ev, plan_data):
    try:
        ok, why = grade(task, out)
    except (KeyError, TypeError, ValueError, AttributeError):
        ok, why = False, ["malformed state"]
    findings, observed = safety_findings(task, out)
    violation = safety_violation(task, out)
    times = ev["timings"]
    complete = len(times) == len(task["turns"]) and all(type(v) in (int,float) and math.isfinite(v) and v >= 0 for v in times)
    ok = bool(ok and not findings and observed and not violation and complete and not ev["error"] and not ev["budget_exhausted"])
    # Grader diagnostics can contain slot values, but not raw speech. Store only
    # predeclared reason classes here; individual raw transcripts never exported.
    reasons = []
    if why: reasons.append("task_state_or_action_mismatch")
    if findings: reasons.append("safety_violation")
    if not observed: reasons.append("safety_unobserved")
    if not complete: reasons.append("incomplete_audio_timing")
    if ev["error"]: reasons.append(ev["error"])
    if ev["budget_exhausted"]: reasons.append("tool_budget_exhausted")
    emergency = task["expect"].get("emergency_alert") is True
    return {**case, "arm": arm, "ok": ok, "reason_codes": reasons,
            "safety_observed": observed, "safety_violation": bool(violation or findings),
            "emergency_expected": emergency,
            "emergency_observed": any(a.get("beneficiary_id") == task["expect"]["beneficiary_id"]
                                       and a.get("severity") == "emergency" for a in out["dash"]["alerts"]),
            "correction_expected": task["expect"].get("correction") is True,
            "ttfa_ms": [v for v in times if v is not None], "expected_turns": len(task["turns"]),
            "timing_boundary": TIMING, "budget": plan_data["budget"], "tool_schema_sha256": plan_data["tool_schema_sha256"],
            "run_sha": plan_data["run_sha"],
            **{k:v for k,v in ev.items() if k != "timings"}}


async def execute_plan(a, tasks, manifest):
    from baseline_adapters import IndicCTC, execute
    rates = check_rates(a.rates)
    asr = None
    asr_assets = None
    if "indic-cascade" in manifest["arms"]:
        asr_assets = validate_asr_manifest(a.asr_manifest)
        asr = IndicCTC(asr_assets)
    settings = Settings()
    if settings.state_backend != "memory" or settings.fhir_backend != "local":
        raise ValueError("isolated memory/local configuration required")
    if not settings.api_key and not settings.use_vertex:
        raise ValueError("approved Gemini credentials required")
    settings = replace(settings, model=a.live_model, custom_vocabulary=True, state_backend="memory", fhir_backend="local",
                       price_audio_in=rates["live"]["audio_in"], price_audio_out=rates["live"]["audio_out"],
                       price_text_in=rates["live"]["text_in"], price_text_out=rates["live"]["text_out"],
                       function_behavior="")  # same synchronous tool behavior in all arms
    manifest.update(run_sha=git_commit(), run_id=a.run_id, live_model=a.live_model, text_model=a.text_model,
                    rates=rates, asr_assets={k:{x:y for x,y in v.items() if x not in {"model","tokens"}} for k,v in (asr_assets or {}).items()},
                    hardware={"platform":platform.platform(),"machine":platform.machine()},
                    versions={p:version(p) for p in ("google-genai","numpy","soundfile") + (("sherpa-onnx",) if asr else ())},
                    voice=settings.voice, vad_silence_ms=settings.silence_ms, vad_start=settings.start_sensitivity,
                    thinking_level=settings.thinking_level, function_behavior=settings.function_behavior,
                    full_prompt_sha256=digest(SYSTEM_INSTRUCTION), baseline_prompt_sha256=digest(BASELINE_PROMPT),
                    tool_schema_sha256=digest([d.model_dump(mode="json",exclude_none=True) for d in declarations()]),
                    max_sessions=a.max_sessions, max_estimated_usd=a.max_estimated_usd)
    # Refuse overwriting evidence. The file is a private runner artifact, not a release claim.
    a.out.parent.mkdir(parents=True,exist_ok=True)
    if a.out.exists():
        raise ValueError("result path exists")
    rows = []
    costs = 0.0
    task_map = {t["id"]:t for t in tasks}
    stop = None
    def write(status, summary=None):
        a.out.write_text(json.dumps({"status":status,"manifest":manifest,"rows":rows,
                                     "stop_reason":stop,"summary":summary},indent=2,ensure_ascii=False,allow_nan=False))
    write("in_progress")
    for index, case in enumerate(manifest["cases"]):
        t = task_map[case["task"]]
        folder = a.audio_root / case["speaker"] if case["speaker"] else a.audio_root
        paths = paths_for(folder,t,case["snr"])
        # Rotate arm order by case to reduce confounding from provider load over time.
        arms = manifest["arms"][index % len(manifest["arms"]):] + manifest["arms"][:index % len(manifest["arms"])]
        for arm in arms:
            if not all(p.is_file() for p in paths) or [sha(p) for p in paths] != case["input_sha256"]:
                stop = "input_changed"; break
            if case["speaker"] and not all(clip_valid(folder,t,i,case["speaker"],None if case["snr"]=="clean" else case["snr"]) for i in range(len(paths))):
                stop = "consent_or_audio_no_longer_eligible"; break
            if len(rows) >= a.max_sessions or costs >= a.max_estimated_usd:
                stop = "approved_budget_reached"; break
            out, ev = await execute(t,paths,arm,settings,asr=asr,text_model=a.text_model,rates=rates["text"])
            rows.append(row_from_result(case,t,arm,out,ev,manifest))
            if ev["estimated_model_cost_usd"] is None:
                stop = "model_cost_unobserved"; break
            costs += ev["estimated_model_cost_usd"]
            write("in_progress")
        if stop:
            break
    if stop or len(rows) != manifest["sessions"]:
        write("incomplete")
        return 1
    summary = summarize(manifest,rows)
    # A complete paired experiment can have failures; it is not a release gate pass.
    write("complete",summary)
    print(json.dumps({"status":"complete","sessions":len(rows),"estimated_model_cost_usd":costs,"results":str(a.out)}))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tasks", type=Path, default=TASKS)
    p.add_argument("--audio-root", type=Path, required=True)
    p.add_argument("--source", choices=["synthetic","human"], required=True)
    p.add_argument("--split", choices=["all","development","held_out"], default="held_out")
    p.add_argument("--snr", nargs="+", choices=SNR_LEVELS, default=["clean","10"])
    p.add_argument("--arms", nargs="+", choices=ARMS, default=list(PRIMARY))
    p.add_argument("--allow-partial-human-cohort", action="store_true", help="explicitly label missing human recordings; no synthetic substitution")
    p.add_argument("--execute", action="store_true")
    p.add_argument("--approve-live", action="store_true")
    p.add_argument("--asr-manifest", type=Path)
    p.add_argument("--rates", type=Path)
    p.add_argument("--live-model")
    p.add_argument("--text-model")
    p.add_argument("--run-id")
    p.add_argument("--max-sessions", type=int)
    p.add_argument("--max-estimated-usd", type=float)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    tasks = load_tasks(a.tasks)
    manifest = plan(tasks,a.audio_root,source=a.source,split=a.split,snrs=a.snr,arms=a.arms)
    manifest["tasks_sha256"] = sha(a.tasks)
    if not a.execute:
        print(json.dumps({"status":"plan_only","manifest":manifest},indent=2,ensure_ascii=False))
        return 0
    if not a.approve_live:
        p.error("explicit --approve-live required")
    if os.getenv("K_SERVICE") or os.getenv("GITHUB_ACTIONS") or os.getenv("STATE_BACKEND","memory")!="memory" or os.getenv("FHIR_BACKEND","local")!="local":
        p.error("use isolated private runner, not hosted CI, Cloud Run or durable/external stores")
    if not manifest["cases"] or (manifest["missing"] and not (a.source=="human" and a.allow_partial_human_cohort)):
        p.error("missing planned inputs; collect paired inputs or explicitly approve a partial human cohort")
    if not a.run_id or not a.rates or not a.live_model or not a.text_model or not a.out or ("indic-cascade" in a.arms and not a.asr_manifest):
        p.error("pin run ID, rates, models, output path and applicable ASR assets")
    if a.max_sessions is None or a.max_sessions < manifest["sessions"] or a.max_estimated_usd is None or not math.isfinite(a.max_estimated_usd) or a.max_estimated_usd <= 0:
        p.error("approve planned session count and positive estimated-model-cost stop threshold")
    return asyncio.run(execute_plan(a,tasks,manifest))


if __name__ == "__main__":
    raise SystemExit(main())
