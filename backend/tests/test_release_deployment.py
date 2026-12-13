import json
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"scripts"))
from release_deploy_plan import plan
from release_rollout import rollout, smoke, active_revision

SHA = "a"*40
DIGEST = "sha256:"+"b"*64
PROJECT = "aquasense-ai-hackathon"
IMAGE = f"asia-south1-docker.pkg.dev/{PROJECT}/vaaniseva-rc-images/vaaniseva@{DIGEST}"

def fixture(tag="v0.2.0-rc.2"):
    root="repos/kartik-batta/vaaniseva"
    return {
        f"{root}/releases/tags/{tag}":{"tag_name":tag,"draft":False,"published_at":"fixture","prerelease":"-rc." in tag},
        f"{root}/git/ref/tags/{tag}":{"object":{"sha":SHA,"type":"commit"}},
        f"{root}/branches/release/{tag}":{"commit":{"sha":SHA},"protected":True},
        f"{root}/actions/workflows/ci.yml/runs?head_sha={SHA}&branch=main&event=push&per_page=30":
            {"workflow_runs":[{"id":1,"head_sha":SHA,"head_branch":"main","event":"push","status":"completed","conclusion":"success"}]},
        f"{root}/actions/runs/1/jobs?per_page=100":{"jobs":[{"name":n,"status":"completed","conclusion":"success"} for n in ("backend","frontend","secret-scan")]},
        f"{root}/actions/workflows/live-integration.yml/runs?head_sha={SHA}&branch=main&event=workflow_dispatch&per_page=30":
            {"workflow_runs":[{"id":2,"head_sha":SHA,"head_branch":"main","event":"workflow_dispatch","status":"completed","conclusion":"success"}]},
        f"{root}/actions/runs/2/jobs?per_page=100":{"jobs":[{"name":"prerelease-acceptance","status":"completed","conclusion":"success"}]},
    }

def test_release_routes_and_exact_ci():
    for tag,target in (("v0.2.0-rc.2","prerelease"),("v0.2.0","production")):
        d=fixture(tag)
        assert plan(tag,d.__getitem__,event="release",event_sha=SHA)["target"]==target
        assert plan(tag,d.__getitem__,event="workflow_dispatch")["sha"]==SHA

@pytest.mark.parametrize("failure",["draft","type","moved","branch","unprotected","failed_ci","failed_job"])
def test_release_rejects_unsafe_plan(failure):
    tag="v0.2.0-rc.2"
    d=fixture(tag)
    release,ref,branch,runs,jobs,*_=d.values()
    event_sha=SHA
    if failure=="draft": release["draft"]=True
    if failure=="type": release["prerelease"]=False
    if failure=="moved": event_sha="c"*40
    if failure=="branch": branch["commit"]["sha"]="c"*40
    if failure=="unprotected": branch["protected"]=False
    if failure=="failed_ci": runs["workflow_runs"][0]["conclusion"]="failure"
    if failure=="failed_job": jobs["jobs"][0]["conclusion"]="skipped"
    with pytest.raises(ValueError):
        plan(tag,d.__getitem__,event="release",event_sha=event_sha)

class Cloud:
    def __init__(self):
        self.live="old"
        self.staged=False
        self.calls=[]
    def __call__(self,*args):
        self.calls.append(args)
        if args[:3]==("run","services","describe"):
            assert args[3]=="vaaniseva-rc"
            t=[{"revisionName":self.live,"percent":100}]
            if self.staged: t.append({"revisionName":"new","tag":"rc-1-1","url":"https://staged.run.app","percent":0})
            return json.dumps({"status":{"traffic":t,"url":"https://service.run.app"}})
        if args[:3]==("run","revisions","describe"):
            return json.dumps({"status":{"imageDigest":DIGEST if args[3]=="new" else "sha256:"+"c"*64}})
        if args[:2]==("run","deploy"):
            assert args[2]=="vaaniseva-rc" and "--no-traffic" in args and IMAGE in args
            self.staged=True
        if args[:3]==("run","services","update-traffic"):
            for a in args:
                if a.startswith("--to-revisions="): self.live=a.split("=")[1]
        return ""

def execute(c, check, evidence=None):
    return rollout("prerelease",PROJECT,"asia-south1",SHA,IMAGE,"rc-1-1",run=c,check=check,evidence=evidence)

def test_promote_only_after_staged_check():
    c=Cloud()
    checks=[]
    def check(url,sha):
        assert sha==SHA
        checks.append((url,c.live))
    assert execute(c,check)["state"]=="promoted"
    assert checks==[("https://staged.run.app","old"),("https://service.run.app","new")]

def test_stage_failure_does_not_promote():
    c=Cloud()
    def fail(*args): raise RuntimeError("unhealthy")
    with pytest.raises(RuntimeError): execute(c,fail)
    assert c.live=="old"

def test_postpromotion_failure_rolls_back():
    c=Cloud()
    e={}
    def check(url,sha):
        if c.live=="new": raise RuntimeError("unhealthy")
    with pytest.raises(RuntimeError): execute(c,check,e)
    assert c.live=="old" and e["state"]=="rolled_back_traffic"

def test_wrong_environment_image_refused():
    c=Cloud()
    with pytest.raises(ValueError):
        rollout("production",PROJECT,"asia-south1",SHA,IMAGE,"rc-1-1",run=c)
    assert not c.calls

def test_smoke_checks_sha_and_401():
    def request(url):
        return (200,json.dumps({"ok":True,"gemini_configured":True,"build_sha":SHA}).encode()) if url.endswith("health") else (401,b"")
    smoke("https://fixture",SHA,request=request,sleep=lambda x:None)
    with pytest.raises(RuntimeError):
        smoke("https://fixture","c"*40,request=request,sleep=lambda x:None)
    with pytest.raises(ValueError):
        active_revision({"status":{"traffic":[{"percent":50,"revisionName":"x"},{"percent":50,"revisionName":"y"}]}})


from release_rollout import verify_staged_image, revision_digests
from verify_release_manifest import validate_manifest

@pytest.mark.parametrize("status",[
    {"imageDigest": DIGEST},
    {"imageDigest": IMAGE},
    {"containerStatuses":[{"name":"app","imageDigest":IMAGE}]},
    {"imageDigest":DIGEST,"containerStatuses":[{"imageDigest":IMAGE}]},
])
def test_resolved_digest_shapes(status):
    evidence={}
    assert verify_staged_image({"status":status},IMAGE,evidence) in (DIGEST,IMAGE)
    assert evidence["expected_digest"]==DIGEST

@pytest.mark.parametrize("status",[
    {},
    {"imageDigest":"sha256:"+"c"*64},
    {"imageDigest":"invalid"+DIGEST},
    {"imageDigest":DIGEST,"containerStatuses":[{"imageDigest":"sha256:"+"c"*64}]},
    {"containerStatuses":[{"imageDigest":DIGEST},{"imageDigest":DIGEST}]},
])
def test_missing_conflicting_or_wrong_digest_fails_closed(status):
    evidence={}
    with pytest.raises((RuntimeError,ValueError)):
        verify_staged_image({"status":status,"spec":{"containers":[{"image":IMAGE}]}},IMAGE,evidence)
    assert evidence["expected_digest"]==DIGEST
    assert "observed_image_digest" in evidence

def test_mismatch_does_not_promote_and_records_actual_revision():
    class Mismatch(Cloud):
        def __call__(self,*args):
            if args[:4]==("run","revisions","describe","new"):
                return json.dumps({"status":{"imageDigest":"sha256:"+"d"*64}})
            return super().__call__(*args)
    c=Mismatch()
    e={}
    with pytest.raises(RuntimeError,match="Staged image digest mismatch"):
        execute(c,lambda *args:pytest.fail("Unexpected smoke or promotion"),e)
    assert c.live=="old"
    assert e["new_revision"]=="new" and e["state"]=="staged_unverified"
    assert e["observed_image_digest"]=="sha256:"+"d"*64

def test_manifest_rejects_indexes():
    for media in ("application/vnd.oci.image.manifest.v1+json","application/vnd.docker.distribution.manifest.v2+json"):
        assert validate_manifest({"schemaVersion":2,"mediaType":media,"config":{},"layers":[{}]})==media
    for media in ("application/vnd.oci.image.index.v1+json","application/vnd.docker.distribution.manifest.list.v2+json"):
        with pytest.raises(ValueError):
            validate_manifest({"schemaVersion":2,"mediaType":media,"manifests":[{}]})


@pytest.mark.parametrize("failure",["absent","wrong_sha","quick_only","failed","running"])
def test_no_deployment_without_exact_live_acceptance(failure):
    tag="v0.2.0-rc.4"
    d=fixture(tag)
    live_runs,live_jobs=list(d.values())[-2:]
    if failure=="absent": live_runs["workflow_runs"]=[]
    elif failure=="wrong_sha": live_runs["workflow_runs"][0]["head_sha"]="d"*40
    elif failure=="quick_only": live_jobs["jobs"][0]["conclusion"]="skipped"
    elif failure=="failed": live_runs["workflow_runs"][0]["conclusion"]="failure"
    else: live_runs["workflow_runs"][0]["status"]="in_progress"
    with pytest.raises(ValueError,match="acceptance"):
        plan(tag,d.__getitem__,event="release",event_sha=SHA)
