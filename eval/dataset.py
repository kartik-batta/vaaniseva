"""Frozen scripted benchmark protocol and consented recording inventory.

This module does not generate human speech or call a model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import soundfile as sf
import numpy as np

HERE = Path(__file__).parent
TASKS = HERE / "tasks" / "benchmark_tasks.json"
CONSENT = "vs32-consent-1"
LEVELS = (0, 5, 10, 20)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_tasks(path=TASKS):
    tasks = json.loads(Path(path).read_text())
    if not isinstance(tasks, list) or len({t["id"] for t in tasks}) != len(tasks):
        raise ValueError("duplicate or invalid tasks")
    return tasks


def clip_valid(root, task, i, speaker, snr=None):
    """A clip is eligible only with current consent, script, assignment and audio hash."""
    try:
        root = Path(root)
        clean = root / task["id"] / f"{i}.wav"
        meta = json.loads(clean.with_suffix(".json").read_text())
        if (meta.get("source") != "human" or meta.get("consent") is not True
                or meta.get("consent_version") != CONSENT or meta.get("speaker") != speaker
                or meta.get("text") != task["turns"][i] or meta.get("split") != task.get("split")
                or meta.get("audio_sha256") != sha(clean)):
            return False
        expires = datetime.fromisoformat(meta["expires_at"])
        if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            return False
        if task.get("recording_slot") != speaker:
            return False
        info = sf.info(clean)
        if (info.samplerate, info.channels, info.subtype) != (16000, 1, "PCM_16") or not 0.1 <= info.duration <= 120:
            return False
        samples, _ = sf.read(clean, dtype="float32")
        if not np.isfinite(samples).all() or np.sqrt(np.mean(samples ** 2)) < 0.0001:
            return False
        if snr is not None:
            noisy = clean.with_name(f"{i}_snr{snr}.wav")
            noise_meta = json.loads(noisy.with_suffix(".json").read_text())
            if (noise_meta.get("clean_sha256") != sha(clean) or noise_meta.get("output_sha256") != sha(noisy)
                    or noise_meta.get("snr_db") != float(snr) or abs(noise_meta.get("achieved_snr_db", -999) - float(snr)) > .05
                    or not noise_meta.get("noise_sha256")):
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError):
        return False


def inventory(tasks, root):
    slots = sorted({t["recording_slot"] for t in tasks})
    rows = []
    for t in tasks:
        slot = t["recording_slot"]
        folder = Path(root) / slot
        count = sum(clip_valid(folder, t, i, slot) for i in range(len(t["turns"])))
        rows.append({"task": t["id"], "split": t["split"], "slot": slot, "turns": len(t["turns"]), "eligible_turns": count,
                     "complete": count == len(t["turns"])})
    completed = [r for r in rows if r["complete"]]
    # A pseudonym assignment cannot establish biological speaker identity.
    # The owner must separately verify unique adults and disjoint speaker groups.
    return {"tasks": len(tasks), "turns": sum(r["turns"] for r in rows),
            "human_complete_tasks": len(completed), "human_eligible_turns": sum(r["eligible_turns"] for r in rows),
            "complete_by_split": {s: sum(r["split"] == s for r in completed) for s in ("development", "held_out")},
            "assigned_slots": slots, "rows": rows}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tasks", type=Path, default=TASKS)
    p.add_argument("--human-root", type=Path, default=HERE / "audio_human")
    p.add_argument("--require-human", action="store_true")
    a = p.parse_args()
    data = inventory(load_tasks(a.tasks), a.human_root)
    data["tasks_sha256"] = sha(a.tasks)
    print(json.dumps(data, indent=2))
    if a.require_human and (data["human_complete_tasks"] < 30 or min(data["complete_by_split"].values()) < 15):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
