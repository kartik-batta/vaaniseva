"""Privacy-limited synthetic telemetry snapshots. No per-record or free-text export."""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timezone

SCHEMA_VERSION = 1
MIN_SAMPLES = 5
# Fixed coarse buckets, no arbitrary metric names, dimensions or labels.
LATENCY = (100, 250, 500, 800, 1200, 2000, 5000, 120000)
COST = (.25, .5, 1, 2, 5, 10, 25, 1000)
METRICS = {
    "ttfa_ms": LATENCY, "bargein_ms": LATENCY, "vad_tail_ms": LATENCY,
    "after_vad_ms": LATENCY, "ws_rtt_ms": LATENCY, "playback_queue_ms": LATENCY,
    "estimated_saved_visit_cost_rs": COST,
}


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def histogram(values, bounds):
    counts = [0] * len(bounds)
    for value in values:
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= bounds[-1]:
            continue
        for i, bound in enumerate(bounds):
            if value <= bound:
                counts[i] += 1
                break
    # Suppress small cohorts. Individual bucket counts may be small: not anonymization.
    return counts if sum(counts) >= MIN_SAMPLES else None


def snapshot_metrics(metrics, visits, day=None):
    rows = []
    for name, bounds in METRICS.items():
        values = (v.get("cost_rs") for v in visits if v.get("confirmed_revision")) if name == "estimated_saved_visit_cost_rs" else (m.get(name) for m in metrics)
        counts = histogram(values, bounds)
        if counts is not None:
            rows.append({"metric": name, "counts": counts})
    data = {"schema_version": SCHEMA_VERSION, "source": "synthetic_demo_snapshot",
            "snapshot_day": day or datetime.now(timezone.utc).date().isoformat(), "histograms": rows}
    return {**data, "snapshot_id": digest(data)}


def validate_snapshot(data):
    if not isinstance(data, dict) or set(data) != {"schema_version","source","snapshot_day","histograms","snapshot_id"}:
        raise ValueError("Unexpected snapshot fields")
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION or data["source"] != "synthetic_demo_snapshot":
        raise ValueError("Invalid snapshot contract")
    day = date.fromisoformat(data["snapshot_day"])
    if day.isoformat() != data["snapshot_day"]:
        raise ValueError("Invalid snapshot day")
    rows = data["histograms"]
    if not isinstance(rows, list) or len(rows) > len(METRICS):
        raise ValueError("Invalid histogram list")
    names = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"metric","counts"} or row["metric"] not in METRICS or row["metric"] in names:
            raise ValueError("Unexpected metric")
        names.add(row["metric"])
        counts = row["counts"]
        if not isinstance(counts, list) or len(counts) != len(METRICS[row["metric"]]) or any(type(v) is not int or not 0 <= v <= 2000 for v in counts) or not MIN_SAMPLES <= sum(counts) <= 2000:
            raise ValueError("Invalid histogram counts")
    if data["snapshot_id"] != digest({k:v for k,v in data.items() if k != "snapshot_id"}):
        raise ValueError("Snapshot integrity mismatch")
    return data


def warehouse_rows(snapshot):
    validate_snapshot(snapshot)
    return [{"snapshot_id":snapshot["snapshot_id"], "snapshot_day":snapshot["snapshot_day"],
             "schema_version":SCHEMA_VERSION, "source":snapshot["source"], "metric":row["metric"],
             "upper_bound":float(bound), "bucket_count":count}
            for row in snapshot["histograms"] for bound,count in zip(METRICS[row["metric"]], row["counts"])]
