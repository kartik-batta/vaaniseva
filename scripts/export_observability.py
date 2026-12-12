#!/usr/bin/env python3
"""Explicit operator-controlled BigQuery snapshot import; plan-only by default."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.observability import digest, validate_snapshot, warehouse_rows

FIELDS = (("snapshot_id","STRING"),("snapshot_day","DATE"),("schema_version","INTEGER"),
          ("source","STRING"),("metric","STRING"),("upper_bound","FLOAT"),("bucket_count","INTEGER"))


def make_plan(snapshot, destination, location):
    validate_snapshot(snapshot)
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,62}[a-z0-9]\.[A-Za-z_][A-Za-z0-9_]{0,127}\.[A-Za-z_][A-Za-z0-9_]{0,127}", destination):
        raise ValueError("Explicit project.dataset.table required")
    if not re.fullmatch(r"[a-z]+(?:-[a-z0-9]+)+", location):
        raise ValueError("Explicit single-region dataset location required")
    rows = warehouse_rows(snapshot)
    if not rows:
        raise ValueError("No eligible aggregate metrics; nothing to publish")
    key = digest({"destination":destination,"location":location,"snapshot_id":snapshot["snapshot_id"]})
    return {"destination":destination,"location":location,"job_id":"vs36_"+key,
            "labels":{"vs36_a":key[:32],"vs36_b":key[32:]},"rows":rows}


def publish(plan, client, bq, conflict_type):
    """One load job per exact snapshot/destination. No table creation or replacement."""
    project,dataset,table = plan["destination"].split(".")
    loc = plan["location"]
    dataset_ref = client.get_dataset(f"{project}.{dataset}")
    if dataset_ref.location.lower() != loc:
        raise ValueError("Dataset location mismatch")
    target = client.get_table(plan["destination"])
    aliases = {"INT64":"INTEGER","FLOAT64":"FLOAT"}
    actual = [(field.name,aliases.get(field.field_type,field.field_type),field.mode) for field in target.schema]
    if actual != [(name,typ,"REQUIRED") for name,typ in FIELDS]:
        raise ValueError("Destination schema mismatch")
    cfg = bq.LoadJobConfig(schema=[bq.SchemaField(name,typ,mode="REQUIRED") for name,typ in FIELDS],
                           create_disposition="CREATE_NEVER",write_disposition="WRITE_APPEND",
                           source_format="NEWLINE_DELIMITED_JSON",ignore_unknown_values=False,
                           max_bad_records=0,labels=plan["labels"])
    try:
        job = client.load_table_from_json(plan["rows"],plan["destination"],job_config=cfg,
                                          job_id=plan["job_id"],location=loc)
    except conflict_type:
        job = client.get_job(plan["job_id"],project=project,location=loc)
    job.result(timeout=120)
    dest = job.destination
    if (job.job_id != plan["job_id"] or job.location.lower() != loc or job.job_type != "load"
            or f"{dest.project}.{dest.dataset_id}.{dest.table_id}" != plan["destination"]
            or job.labels != plan["labels"] or job.error_result or job.errors
            or job.output_rows != len(plan["rows"])):
        raise ValueError("Job receipt does not match the expected load")
    return {"status":"provider_reported_loaded","job_id":job.job_id,"rows":job.output_rows,
            "location":loc,"destination":plan["destination"]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot",type=Path)
    p.add_argument("--destination",required=True)
    p.add_argument("--location",required=True)
    p.add_argument("--approve-cloud-write",action="store_true")
    a=p.parse_args()
    plan=make_plan(json.loads(a.snapshot.read_text()),a.destination,a.location)
    if not a.approve_cloud_write:
        print(json.dumps({"status":"plan_only", "destination":plan["destination"],"location":plan["location"],
                          "job_id":plan["job_id"],"rows":len(plan["rows"])},indent=2))
        return
    from google.cloud import bigquery
    from google.api_core.exceptions import Conflict
    client=bigquery.Client(project=a.destination.split(".")[0],location=a.location)
    print(json.dumps(publish(plan,client,bigquery,Conflict),indent=2))


if __name__=="__main__":
    main()
