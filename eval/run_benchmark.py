"""Explicit private-runner orchestration. Never invokes paid model calls without --approve-live."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from dataset import TASKS, inventory, load_tasks, LEVELS, sha
from make_noisy_set import generate

HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--human-root", required=True, type=Path)
    p.add_argument("--tts-root", required=True, type=Path, help="already synthesized 60-task clips")
    p.add_argument("--smoke-audio", required=True, type=Path, help="original five-task synthetic clips")
    p.add_argument("--noise", required=True, type=Path)
    p.add_argument("--approve-live", action="store_true")
    a = p.parse_args()
    tasks = load_tasks()
    info = inventory(tasks, a.human_root)
    if info["human_complete_tasks"] < 30 or min(info["complete_by_split"].values()) < 15:
        p.error("human preflight failed; collect 15 complete tasks per split first")
    if not a.approve_live:
        p.error("explicit --approve-live required; this runs hundreds of paid sessions")
    if any(not os.getenv(k) for k in ("GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GEMINI_LIVE_MODEL")):
        p.error("set exact commit, unique run ID/attempt and selected model")
    if any(not (a.tts_root / t["id"] / f"{i}.wav").is_file() for t in tasks for i in range(len(t["turns"]))):
        p.error("complete synthetic clips required")
    results = HERE / "results"
    if results.exists() and any(results.glob("*.json")):
        p.error("archive previous results before starting; refusing stale evidence")
    results.mkdir(exist_ok=True)
    info["tasks_sha256"] = sha(TASKS)
    info["noise_sha256"] = sha(a.noise)
    (results / "recording_inventory.json").write_text(json.dumps(info, indent=2))
    generate(a.tts_root, a.noise, LEVELS, 7)
    for slot in info["assigned_slots"]:
        if any(r["slot"] == slot and r["complete"] for r in info["rows"]):
            generate(a.human_root / slot, a.noise, LEVELS, 7)
    failed = []
    def run(name, script, *args):
        code = subprocess.run([sys.executable, str(HERE / script), *map(str, args)], check=False).returncode
        if code:
            failed.append(name)
    run("typed", "run_eval.py", "--tasks", TASKS, "--mode", "text", "--label", "ci-text")
    for level in (None, *LEVELS):
        suffix = "clean" if level is None else f"snr{level}"
        noise = [] if level is None else ["--snr", str(level)]
        run("synthetic-" + suffix, "run_eval.py", "--tasks", TASKS, "--mode", "audio",
            "--audio-dir", a.tts_root, "--label", "ci-audio-" + suffix, *noise)
        for slot in info["assigned_slots"]:
            if any(r["slot"] == slot and r["complete"] for r in info["rows"]):
                run(slot + "-" + suffix, "run_eval.py", "--tasks", TASKS, "--mode", "audio",
                    "--audio-dir", a.human_root / slot, "--source", "human", "--speaker", slot,
                    "--label", f"ci-human-{slot}-{suffix}", *noise)
    # Reset the disposable server before scenario/browser suites to avoid inherited alerts.
    import httpx
    httpx.post("http://localhost:8000/api/demo/reset", timeout=10).raise_for_status()
    run("scenarios", "scenarios.py", "--audio-dir", a.smoke_audio, "--strict")
    httpx.post("http://localhost:8000/api/demo/reset", timeout=10).raise_for_status()
    run("browser", "browser_e2e.py", "--audio-dir", a.smoke_audio, "--noise", a.noise)
    run("strict gate", "release_gate.py", "--tasks", TASKS)
    print("Failed steps:", failed)
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
