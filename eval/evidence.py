"""Provenance recorded in every evaluation output, not inferred from its filename."""
import hashlib
import os
from pathlib import Path

BOUNDARY = "last_input_frame_sent_to_first_audio_received_v1"


def provenance(tasks=None):
    data = {"sha": os.getenv("GITHUB_SHA", ""), "run_id": os.getenv("GITHUB_RUN_ID", ""),
            "attempt": os.getenv("GITHUB_RUN_ATTEMPT", ""), "model": os.getenv("GEMINI_LIVE_MODEL", "")}
    if tasks is not None:
        data["tasks_sha256"] = hashlib.sha256(Path(tasks).read_bytes()).hexdigest()
    return data
