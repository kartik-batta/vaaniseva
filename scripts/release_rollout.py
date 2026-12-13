"""Stage an immutable image on an existing public synthetic service and verify before promotion."""
import json
import os
import re
import subprocess
import time
import urllib.request
import urllib.error
from pathlib import Path

TARGETS = {"prerelease": ("vaaniseva-rc", "vaaniseva-rc-images"), "production": ("vaaniseva", "vaaniseva-prod-images")}


def gcloud(*args):
    return subprocess.check_output(["gcloud", *args, "--quiet"], text=True)


def active_revision(service):
    live = [r for r in service["status"]["traffic"] if r.get("percent", 0) > 0]
    if len(live) != 1 or live[0]["percent"] != 100 or not live[0].get("revisionName"):
        raise ValueError("Expected one existing revision at 100%; review traffic manually")
    return live[0]["revisionName"]


def http(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read(65536)
    except urllib.error.HTTPError as e:
        return e.code, b""


def smoke(url, sha, request=http, sleep=time.sleep):
    for _ in range(10):
        try:
            status, body = request(url.rstrip("/") + "/api/health")
            h = json.loads(body) if status == 200 else {}
            if (h.get("ok") is True and h.get("gemini_configured") is True and h.get("build_sha") == sha
                    and request(url.rstrip("/") + "/api/dashboard")[0] == 401):
                return
        except (OSError, ValueError):
            pass
        sleep(5)
    raise RuntimeError("Health, exact build SHA or unauthenticated API check failed")


def rollout(target, project, region, sha, image, route, *, run=gcloud, check=smoke, evidence=None):
    if target not in TARGETS or project != "aquasense-ai-hackathon" or region != "asia-south1":
        raise ValueError("Unexpected deployment target")
    service, repo = TARGETS[target]
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(
            re.escape(f"{region}-docker.pkg.dev/{project}/{repo}/vaaniseva@") + r"sha256:[a-f0-9]{64}", image):
        raise ValueError("Invalid immutable image or source SHA")
    if not re.fullmatch(r"rc-[0-9]+-[0-9]+", route):
        raise ValueError("Invalid unique revision tag")
    flags = ("--project", project, "--region", region)
    def describe():
        return json.loads(run("run", "services", "describe", service, *flags, "--format=json"))
    def traffic(revision):
        run("run", "services", "update-traffic", service, *flags, f"--to-revisions={revision}=100")
    def revision_info(name):
        return json.loads(run("run", "revisions", "describe", name, *flags, "--format=json"))
    e = evidence if evidence is not None else {}
    before = describe()
    previous = active_revision(before)
    old_digest = revision_info(previous)["status"].get("imageDigest")
    if not old_digest:
        raise ValueError("Previous revision digest unavailable")
    url = before["status"]["url"]
    e.update(target=target, service=service, source_sha=sha, image=image, previous_revision=previous,
             previous_image_digest=old_digest, url=url, state="staging")
    if any(r.get("tag") == route for r in before["status"]["traffic"]):
        raise ValueError("Staging route already exists")
    run("run", "deploy", service, *flags, "--image", image, "--no-traffic", "--tag", route,
        "--update-env-vars", f"APP_BUILD_SHA={sha}")
    staged = describe()
    if active_revision(staged) != previous:
        raise RuntimeError("Traffic changed concurrently; manual intervention required")
    matches = [r for r in staged["status"]["traffic"] if r.get("tag") == route]
    if len(matches) != 1 or not matches[0].get("url") or not matches[0].get("revisionName"):
        raise RuntimeError("Staged revision route unavailable")
    new = matches[0]["revisionName"]
    digest = revision_info(new)["status"].get("imageDigest", "")
    if not digest.endswith(image.split("@")[-1]):
        raise RuntimeError("Staged image digest mismatch")
    e.update(new_revision=new, new_image_digest=digest, staged_url=matches[0]["url"], state="staged")
    check(matches[0]["url"], sha)
    if active_revision(describe()) != previous:
        raise RuntimeError("Traffic changed during smoke check; stop")
    e["state"] = "promoting"
    try:
        traffic(new)
        if active_revision(describe()) != new:
            raise RuntimeError("Promotion not verified")
        check(url, sha)
        if target == "production":
            check("https://vaaniseva.cloud.run", sha)
    except Exception:
        e["state"] = "promotion_failed"
        if active_revision(describe()) == new:
            traffic(previous)
            if active_revision(describe()) == previous:
                e["state"] = "rolled_back_traffic"
        raise
    e["state"] = "promoted"
    try:
        run("run", "services", "update-traffic", service, *flags, f"--remove-tags={route}")
    except subprocess.CalledProcessError:
        e["tag_cleanup_pending"] = True
    return e


if __name__ == "__main__":
    evidence = {}
    try:
        rollout(os.environ["TARGET"], os.environ["PROJECT"], os.environ["REGION"], os.environ["SHA"],
                os.environ["IMAGE"], f"rc-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}", evidence=evidence)
    finally:
        if evidence.get("state") in {"staging", "staged", "promotion_failed", "rolled_back_traffic"}:
            # Failed staged routes must not remain directly reachable if cleanup is possible.
            try:
                gcloud("run", "services", "update-traffic", evidence["service"],
                       "--project", os.environ["PROJECT"], "--region", os.environ["REGION"],
                       "--remove-tags", f"rc-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}")
            except Exception:
                evidence["tag_cleanup_pending"] = True
        Path("rollout-evidence.json").write_text(json.dumps(evidence, indent=2))
        print(json.dumps(evidence, indent=2))
