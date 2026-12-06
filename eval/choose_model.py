"""Pick the Live model for the CI run from the latest smoke-test results.

Rule: an explicit request wins; otherwise the first working model (in the smoke test's preference
order) that did NOT produce a phantom turn from noise alone; otherwise the first working model.
Writes GEMINI_LIVE_MODEL to $GITHUB_ENV when running in Actions.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent


def choose(results: list[dict], requested: str = "") -> tuple[str, str]:
    if requested:
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", requested):
            raise ValueError("invalid model name")
        return requested, "requested"
    working = [r for r in results if r.get("works")]
    if not working:
        raise LookupError("No Live model worked with this key; see the smoke test output.")
    calm = [r for r in working if not (r.get("noise_only") or {}).get("phantom_turn")]
    if calm:
        return calm[0]["model"], "first working model with no phantom turn from noise"
    return working[0]["model"], "first working model (all reacted to noise)"


def main() -> int:
    files = sorted(glob.glob(str(HERE / "results" / "smoke_*.json")))
    results = json.loads(Path(files[-1]).read_text()) if files else []
    try:
        model, why = choose(results, os.getenv("REQUESTED", "").strip())
    except (ValueError, LookupError) as exc:
        print(exc)
        return 1
    if os.getenv("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as fh:
            fh.write(f"GEMINI_LIVE_MODEL={model}\n")
    print(f"Using {model} ({why})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
