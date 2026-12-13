"""Isolated synthetic demo deployment; never targets stable or prerelease services."""
import json
import os
import re
import subprocess
import time
import urllib.request
import urllib.error
from pathlib import Path
from release_rollout import active_revision, verify_staged_image, revision_digests
from release_deploy_plan import api, REQUIRED_JOBS, REPO

PROJECT = "aquasense-ai-hackathon"
REGION = "asia-south1"
SERVICE = "vaaniseva-demo"
RUNTIME = f"vaaniseva-demo-runtime@{PROJECT}.iam.gserviceaccount.com"
IMAGE_PREFIX = f"{REGION}-docker.pkg.dev/{PROJECT}/vaaniseva-demo-images/vaaniseva@"
ENV = {"SYNTHETIC_DEMO_ONLY": "true", "STATE_BACKEND": "memory", "FHIR_BACKEND": "local",
       "TEST_SMS_ENABLED": "false", "GOOGLE_GENAI_USE_VERTEXAI": "false", "APP_LOCAL_DEV": "false",
       "LIVE_DIAGNOSTICS": "false", "FHIR_VALIDATE_ABDM": "false"}
SECRETS = {"GEMINI_API_KEY": "vaaniseva-demo-gemini-key", "APP_ACCESS_CODE": "vaaniseva-demo-access-code"}


def ci_gate(sha, fetch=api):
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Invalid SHA")
    root = f"repos/{REPO}"
    branch = fetch(f"{root}/branches/main")
    if branch["commit"]["sha"] != sha or not branch.get("protected"):
        raise ValueError("Only current protected main is eligible")
    runs = fetch(f"{root}/actions/workflows/ci.yml/runs?head_sha={sha}&branch=main&event=push&per_page=30")["workflow_runs"]
    eligible = [r for r in runs if r["head_sha"] == sha and r["head_branch"] == "main" and r["event"] == "push"]
    if not eligible:
        raise ValueError("Exact main CI missing")
    run = max(eligible, key=lambda r: r["id"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        raise ValueError("Exact main CI not successful")
    jobs = fetch(f"{root}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    if not REQUIRED_JOBS <= {j["name"] for j in jobs if j["status"] == "completed" and j["conclusion"] == "success"}:
        raise ValueError("Required CI jobs missing")
    return run["id"]


def assert_private(service, policy):
    annotations = service.get("metadata", {}).get("annotations", {})
    if annotations.get("run.googleapis.com/invoker-iam-disabled", "false").lower() != "false":
        raise ValueError("Invoker IAM check disabled")
    for binding in policy.get("bindings", []):
        if set(binding.get("members", [])) & {"allUsers", "allAuthenticatedUsers"}:
            raise ValueError("Public IAM binding forbidden")


def assert_revision(revision, sha):
    spec = revision["spec"]
    if spec.get("serviceAccountName") != RUNTIME or len(spec.get("containers", [])) != 1:
        raise ValueError("Unexpected runtime identity or containers")
    env = {e["name"]: e for e in spec["containers"][0].get("env", [])}
    expected = {**ENV, "APP_BUILD_SHA": sha}
    if set(env) != set(expected) | set(SECRETS):
        raise ValueError("Unexpected environment variables")
    for name, value in expected.items():
        if env[name] != {"name": name, "value": value}:
            raise ValueError("Unsafe demo environment")
    for name, secret in SECRETS.items():
        e = env[name]
        if "value" in e or e.get("valueFrom", {}).get("secretKeyRef", {}).get("name") != secret:
            raise ValueError("Unexpected secret reference")


def gcloud(*args):
    return subprocess.check_output(["gcloud", *args, "--quiet"], text=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, token=""):
    if not re.fullmatch(r"https://[a-z0-9-]+[.]([a-z0-9-]+[.])*run[.]app(?:/api/(?:health|dashboard))?", url):
        raise ValueError("Unexpected Cloud Run URL")
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token} if token else {})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as res:
            return res.status, res.read(65536)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def smoke(url, sha, token, call=request, sleep=time.sleep):
    for _ in range(12):
        try:
            public, _ = call(url + "/api/health", "")
            if public not in (401, 403):
                raise ValueError("Demo not private")
            status, body = call(url + "/api/health", token)
            data = json.loads(body) if status == 200 else {}
            if (data.get("ok") is True and data.get("build_sha") == sha
                    and data.get("synthetic_demo_only") is True and data.get("gemini_configured") is True
                    and data.get("state_backend") == "memory" and data.get("fhir_backend") == "local"
                    and data.get("test_sms_enabled") is False and data.get("model_backend") == "developer_api"
                    and call(url + "/api/dashboard", token)[0] == 401):
                return
        except (OSError, json.JSONDecodeError):
            pass
        sleep(5)
    raise RuntimeError("Demo smoke failed")


def rollout(sha, image, route, token, run=gcloud, check=smoke):
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(re.escape(IMAGE_PREFIX) + r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Invalid demo image or SHA")
    if not re.fullmatch(r"demo-[0-9]+-[0-9]+", route) or not token:
        raise ValueError("Invalid route or missing identity token")
    flags = ("--project", PROJECT, "--region", REGION)
    def describe():
        return json.loads(run("run", "services", "describe", SERVICE, *flags, "--format=json"))
    def privacy(s):
        assert_private(s, json.loads(run("run", "services", "get-iam-policy", SERVICE, *flags, "--format=json")))
    def revision(name):
        return json.loads(run("run", "revisions", "describe", name, *flags, "--format=json"))
    def traffic(name):
        run("run", "services", "update-traffic", SERVICE, *flags, f"--to-revisions={name}=100")
    before = describe()
    privacy(before)
    previous = active_revision(before)
    revision_digests(revision(previous))
    url = before["status"]["url"]
    if any(r.get("tag") == route for r in before["status"]["traffic"]):
        raise ValueError("Duplicate staging route")
    evidence = {"source_sha": sha, "image": image, "previous_revision": previous, "service": SERVICE, "url": url}
    try:
        run("run", "deploy", SERVICE, *flags, "--image", image, "--no-traffic", "--tag", route,
            "--service-account", RUNTIME, "--set-env-vars", ",".join(f"{k}={v}" for k,v in {**ENV,"APP_BUILD_SHA":sha}.items()),
            "--set-secrets", ",".join(f"{k}={v}:latest" for k,v in SECRETS.items()),
            "--max-instances", "1", "--min-instances", "0", "--timeout", "900", "--concurrency", "16")
        staged = describe()
        privacy(staged)
        if active_revision(staged) != previous:
            raise RuntimeError("Concurrent traffic change")
        matches = [r for r in staged["status"]["traffic"] if r.get("tag") == route]
        if len(matches) != 1:
            raise ValueError("Missing staged route")
        new = matches[0]["revisionName"]
        rev = revision(new)
        assert_revision(rev, sha)
        verify_staged_image(rev, image, evidence)
        check(matches[0]["url"], sha, token)
        current = describe()
        privacy(current)
        if active_revision(current) != previous:
            raise RuntimeError("Concurrent traffic change")
        try:
            traffic(new)
            current = describe()
            privacy(current)
            if active_revision(current) != new:
                raise RuntimeError("Promotion not verified")
            check(url, sha, token)
        except Exception:
            if active_revision(describe()) == new:
                traffic(previous)
            raise
        evidence.update(new_revision=new, state="promoted_demo_only")
        return evidence
    finally:
        # No other service or tag is affected. On failure, inspect the job and remove
        # this staging tag manually if cleanup itself fails.
        run("run", "services", "update-traffic", SERVICE, *flags, f"--remove-tags={route}")


if __name__ == "__main__":
    if os.environ.get("GITHUB_REPOSITORY") != REPO or os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise SystemExit("Unexpected repository/ref")
    sha = os.environ["GITHUB_SHA"]
    if os.environ.get("DEMO_APPROVED_SHA") != sha:
        raise SystemExit("Exact synthetic demo approval required")
    ci = ci_gate(sha)
    if os.environ.get("DEMO_PHASE") == "plan":
        print("Exact main CI:", ci)
    else:
        result = rollout(sha, os.environ["IMAGE"], f"demo-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}", os.environ["DEMO_ID_TOKEN"])
        result["ci_run"] = ci
        Path("demo-evidence.json").write_text(json.dumps(result, indent=2))
