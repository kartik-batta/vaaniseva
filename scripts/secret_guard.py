"""Find or remove secrets in files, without ever printing a secret.

  python scripts/secret_guard.py scan --tracked                 # every file tracked by git (regular CI)
  python scripts/secret_guard.py scan eval/results server.log   # given files/folders (live CI, before upload)
  python scripts/secret_guard.py redact eval/results server.log # rewrite those files with secrets replaced

Looks for secret-shaped tokens (Google API keys, OAuth tokens, private keys, key= URL parameters)
and for the exact values of GEMINI_API_KEY / GOOGLE_API_KEY if they are set in the environment.
Findings are reported as file:line and pattern name only. Exit code 1 if anything is found.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.security import PATTERNS, SECRET_ENV_VARS, redact  # noqa: E402

NAMES = ["google-api-key", "oauth-token", "private-key", "url-key-param"]
SKIP_SUFFIXES = {".wav", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".zip", ".pdf"}


def files_from(paths: list[str], tracked: bool) -> list[Path]:
    if tracked:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        return [ROOT / p for p in out.decode().split("\0") if p]
    found: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            found += [f for f in p.rglob("*") if f.is_file()]
        elif p.is_file():
            found.append(p)
    return found


def read_text(path: Path) -> str | None:
    if path.suffix.lower() in SKIP_SUFFIXES:
        return None
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def findings(path: Path, text: str) -> list[str]:
    import os

    values = [(n, os.environ[n]) for n in SECRET_ENV_VARS if len(os.environ.get(n, "")) >= 8]
    hits = []
    for no, line in enumerate(text.splitlines(), 1):
        for name, value in values:
            if value in line:
                hits.append(f"{path}:{no}: value of ${name}")
        for pname, pat in zip(NAMES, PATTERNS):
            if pat.search(line) and "[REDACTED]" not in pat.search(line).group(0):
                hits.append(f"{path}:{no}: {pname}")
    # private keys span lines
    if PATTERNS[2].search(text):
        hits.append(f"{path}: private-key block")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["scan", "redact"])
    ap.add_argument("paths", nargs="*")
    ap.add_argument("--tracked", action="store_true", help="scan files tracked by git")
    a = ap.parse_args()
    files = files_from(a.paths, a.tracked)
    problems: list[str] = []
    changed = 0
    for f in files:
        text = read_text(f)
        if text is None:
            continue
        if a.mode == "redact":
            clean = redact(text)
            if clean != text:
                f.write_text(clean, encoding="utf-8")
                changed += 1
        else:
            problems += findings(f.relative_to(ROOT) if f.is_relative_to(ROOT) else f, text)
    if a.mode == "redact":
        print(f"secret_guard: redacted {changed} file(s) of {len(files)} checked")
        return 0
    if problems:
        print("secret_guard: possible secrets found (values not shown):")
        print("\n".join(f"  {p}" for p in sorted(set(problems))))
        return 1
    print(f"secret_guard: no secrets found in {len(files)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
