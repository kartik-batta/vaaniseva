"""Read-only release validation. No cloud credentials or deploy actions."""
import json
import os
import re
import subprocess
import urllib.parse

REPO = "kartik-batta/vaaniseva"
SHA = re.compile(r"[a-f0-9]{40}")
VERSION = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-rc\.[1-9]\d*)?")
REQUIRED_JOBS = {"backend", "frontend", "secret-scan"}


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", path], text=True))


def plan(tag, fetch, *, event, event_sha=None):
    if event not in {"release","workflow_dispatch"} or not VERSION.fullmatch(tag or ""):
        raise ValueError("Use published vMAJOR.MINOR.PATCH or vMAJOR.MINOR.PATCH-rc.N")
    root = f"repos/{REPO}"
    encoded = urllib.parse.quote(tag, safe="")
    release = fetch(f"{root}/releases/tags/{encoded}")
    prerelease = "-rc." in tag
    if release["tag_name"] != tag or release["draft"] or not release.get("published_at") or release["prerelease"] != prerelease:
        raise ValueError("Published release type must match the tag")
    obj = fetch(f"{root}/git/ref/tags/{encoded}")["object"]
    for _ in range(5):
        if obj["type"] != "tag":
            break
        obj = fetch(f"{root}/git/tags/{obj['sha']}")["object"]
    sha = obj["sha"]
    if obj["type"] != "commit" or not SHA.fullmatch(sha):
        raise ValueError("Tag must resolve to a commit")
    if event == "release" and sha != event_sha:
        raise ValueError("Release tag moved since event")
    branch = fetch(f"{root}/branches/release/{encoded}")
    if branch["commit"]["sha"] != sha or branch.get("protected") is not True:
        raise ValueError("Tag must match its protected frozen release branch")
    runs = fetch(f"{root}/actions/workflows/ci.yml/runs?head_sha={sha}&branch=main&event=push&per_page=30")["workflow_runs"]
    matches = [r for r in runs if r["head_sha"] == sha and r["head_branch"] == "main" and r["event"] == "push"]
    if not matches:
        raise ValueError("No exact-commit main CI run")
    run = max(matches, key=lambda r: r["id"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError("Latest exact-commit main CI is not green")
    jobs = fetch(f"{root}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    if not REQUIRED_JOBS <= {j["name"] for j in jobs if j["status"] == "completed" and j["conclusion"] == "success"}:
        raise ValueError("Required CI jobs did not pass")
    # Ordinary quick/full or skipped push runs never qualify.
    live_runs = fetch(f"{root}/actions/workflows/live-integration.yml/runs?head_sha={sha}&branch=main&event=workflow_dispatch&per_page=30")["workflow_runs"]
    eligible = []
    for live in live_runs:
        if live["head_sha"] != sha or live["head_branch"] != "main" or live["event"] != "workflow_dispatch":
            continue
        live_jobs = fetch(f"{root}/actions/runs/{live['id']}/jobs?per_page=100")["jobs"]
        # A skipped marker job means a different profile. A failed/canceled
        # pre-release run is also excluded from success evidence.
        if any(j["name"] == "prerelease-acceptance" and j["status"] == "completed" and j["conclusion"] == "success" for j in live_jobs):
            eligible.append(live)
    if not eligible:
        raise ValueError("No successful exact-commit pre-release functional acceptance. Run the manual pre-release profile before publishing.")
    accepted = max(eligible, key=lambda r: r["id"])
    if accepted["status"] != "completed" or accepted["conclusion"] != "success":
        raise ValueError("Pre-release acceptance workflow did not pass")
    return {"sha": sha, "tag": tag, "target": "prerelease" if prerelease else "production", "ci_run": run["id"], "acceptance_run": accepted["id"]}


if __name__ == "__main__":
    if os.environ["GITHUB_REPOSITORY"] != REPO:
        raise SystemExit("Unexpected repository")
    result = plan(os.environ["RELEASE_TAG"], api, event=os.environ["GITHUB_EVENT_NAME"], event_sha=os.environ["GITHUB_SHA"])
    print(json.dumps(result))
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        for key in ("sha", "tag", "target"):
            print(f"{key}={result[key]}", file=out)
