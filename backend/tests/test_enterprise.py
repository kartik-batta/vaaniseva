import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from app import main, sessions, genai_client
from app.observability import snapshot_metrics, validate_snapshot, warehouse_rows

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/"scripts"))
import export_observability as eo


def test_vertex_adc_explicit_route(monkeypatch):
    import google.auth
    for name in ("GOOGLE_API_KEY","GEMINI_API_KEY"):
        monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT","demo-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION","asia-south1")
    monkeypatch.setenv("VERTEX_API_VERSION","v1beta1")
    monkeypatch.setenv("REQUIRE_REGIONAL_ENDPOINT","true")
    monkeypatch.setattr(google.auth,"default",lambda **kw:("fixture-adc","ignored-project"))
    monkeypatch.setattr(genai_client.genai,"Client",lambda **kw:kw)
    args=genai_client.make_client(use_vertex=True)
    assert args["vertexai"] is True and args["credentials"]=="fixture-adc"
    assert args["project"]=="demo-project" and args["location"]=="asia-south1"
    assert args["http_options"].api_version=="v1beta1" and "api_key" not in args
    with pytest.raises(ValueError,match="ADC"):
        genai_client.make_client("fixture",True)
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION","global")
    with pytest.raises(ValueError,match="Global"):
        genai_client.make_client(use_vertex=True)
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION","asia-south1")
    monkeypatch.setenv("GOOGLE_API_KEY","fixture")
    with pytest.raises(ValueError,match="Remove API"):
        genai_client.make_client(use_vertex=True)


def test_vertex_requires_explicit_project_location(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT",raising=False)
    with pytest.raises(ValueError,match="PROJECT"):
        genai_client.vertex_configuration()
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT","demo-project")
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION",raising=False)
    with pytest.raises(ValueError,match="LOCATION"):
        genai_client.vertex_configuration()


def sample():
    return snapshot_metrics([{"ttfa_ms":v,"visit_id":"private-id","transcript":"do not export","at":"exact time"}
        for v in [0,100,251,799,1000,2000,float("nan"),-1,True,"100"]],[],
        day="2026-12-06")


def test_aggregate_only_allowlist_and_small_groups():
    s=sample()
    assert s["histograms"]==[{"metric":"ttfa_ms","counts":[2,0,1,1,1,1,0,0]}]
    text=json.dumps(s)
    assert "private-id" not in text and "transcript" not in text and "exact time" not in text
    assert not snapshot_metrics([{"ttfa_ms":100}]*4,[])["histograms"]
    assert validate_snapshot(s)==s
    assert len(warehouse_rows(s))==8
    with pytest.raises(ValueError):
        validate_snapshot({**s,"extra":"sensitive"})
    s["histograms"][0]["counts"][0]+=1
    with pytest.raises(ValueError,match="integrity"):
        validate_snapshot(s)


def test_export_admin_only_and_scope(monkeypatch,tmp_path):
    monkeypatch.setattr(main.settings,"access_code","asha-fixture")
    monkeypatch.setattr(main.settings,"admin_access_code","admin-fixture")
    monkeypatch.setattr(main.settings,"data_dir",tmp_path)
    monkeypatch.setattr(main,"registry",sessions.Sessions())
    a=TestClient(main.app,base_url="https://testserver")
    b=TestClient(main.app,base_url="https://testserver")
    assert a.get("/api/observability/export").status_code==401
    assert a.post("/api/login",json={"code":"asha-fixture"}).status_code==200
    assert a.get("/api/observability/export").status_code==403
    assert b.post("/api/login",json={"code":"admin-fixture"}).status_code==200
    result=b.get("/api/observability/export")
    assert result.status_code==200
    assert validate_snapshot(result.json())["histograms"]==[]


class FakeConflict(Exception):
    pass


class FakeBQ:
    SchemaField=staticmethod(lambda name,field_type,mode:NS(name=name,field_type=field_type,mode=mode))
    LoadJobConfig=staticmethod(lambda **kw:NS(**kw))


class FakeClient:
    def __init__(self,plan):
        self.plan=plan
        self.calls=0
        self.location=plan["location"]
        self.job=NS(job_id=plan["job_id"],location=self.location,job_type="load",
                    destination=NS(project="demo-project",dataset_id="metrics",table_id="snapshots"),
                    labels=plan["labels"],error_result=None,errors=None,output_rows=len(plan["rows"]),
                    result=lambda **kw:None)
    def get_dataset(self,ref):
        return NS(location=self.location)
    def get_table(self,ref):
        return NS(schema=[FakeBQ.SchemaField(n,t,"REQUIRED") for n,t in eo.FIELDS])
    def load_table_from_json(self,rows,destination,job_config,**kw):
        self.calls+=1
        assert job_config.create_disposition=="CREATE_NEVER"
        assert job_config.write_disposition=="WRITE_APPEND"
        assert rows==self.plan["rows"] and kw["job_id"]==self.job.job_id
        if self.calls>1:
            raise FakeConflict()
        return self.job
    def get_job(self,*args,**kwargs):
        return self.job


def test_load_job_idempotent_and_receipt_matching():
    plan=eo.make_plan(sample(),"demo-project.metrics.snapshots","asia-south1")
    assert plan==eo.make_plan(sample(),"demo-project.metrics.snapshots","asia-south1")
    c=FakeClient(plan)
    assert eo.publish(plan,c,FakeBQ,FakeConflict)["rows"]==8
    assert eo.publish(plan,c,FakeBQ,FakeConflict)["job_id"]==plan["job_id"]
    c.job.output_rows=7
    with pytest.raises(ValueError,match="receipt"):
        eo.publish(plan,c,FakeBQ,FakeConflict)
    c.location="us-central1"
    with pytest.raises(ValueError,match="location"):
        eo.publish(plan,c,FakeBQ,FakeConflict)


def test_plan_only_refuses_empty_or_unapproved_destination():
    with pytest.raises(ValueError):
        eo.make_plan(snapshot_metrics([],[]),"demo-project.metrics.snapshots","asia-south1")
    with pytest.raises(ValueError):
        eo.make_plan(sample(),"demo-project.metrics.snapshots","global")
    with pytest.raises(ValueError):
        eo.make_plan(sample(),"bad; command","asia-south1")


def test_vertex_deploy_stub_no_api_key(tmp_path):
    stub=tmp_path/"gcloud"
    stub.write_text("#!/bin/bash\nprintf '%s\\n' \"$*\" >> \"$CALLS\"\nif [[ \"$*\" == 'run services describe'* ]]; then echo https://fixture.run.app; fi\n")
    stub.chmod(0o755)
    calls=tmp_path/"calls.txt"
    env={**os.environ,"PATH":str(tmp_path)+":"+os.environ["PATH"],"CALLS":str(calls),
         "PROJECT":"demo-project","DEPLOY_ONLY":"true","MODEL_BACKEND":"vertex",
         "VERTEX_LOCATION":"asia-south1","RUNTIME_SA":"runtime@demo-project.iam.gserviceaccount.com",
         "REQUIRE_REGIONAL_ENDPOINT":"true","FHIR_BACKEND":"local","STATE_BACKEND":"memory"}
    subprocess.run(["bash","deploy/cloud_run.sh"],cwd=ROOT,env=env,check=True,capture_output=True)
    cmd=calls.read_text()
    assert "GOOGLE_GENAI_USE_VERTEXAI=true" in cmd and "GOOGLE_CLOUD_LOCATION=asia-south1" in cmd
    assert "GEMINI_API_KEY=" not in cmd and "services enable" not in cmd
    for patch in ({"RUNTIME_SA":""},{"VERTEX_LOCATION":"global"},{"DEPLOY_ONLY":"false"}):
        assert subprocess.run(["bash","deploy/cloud_run.sh"],cwd=ROOT,env={**env,**patch},capture_output=True).returncode!=0
