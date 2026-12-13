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
    release,ref,branch,runs,jobs=d.values()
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
