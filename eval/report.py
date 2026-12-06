"""Render eval/results/*.json as a Markdown summary (for $GITHUB_STEP_SUMMARY).

  python eval/report.py >> "$GITHUB_STEP_SUMMARY"
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RESULTS = Path(__file__).parent / "results"


def fmt_ms(v):
    return f"{v} ms" if v is not None else "–"


def render(results: Path = RESULTS) -> str:
    out = ["# VaaniSeva live integration (real Gemini API)", ""]
    smoke = sorted(results.glob("smoke_*.json"))
    if smoke:
        out += ["## Model smoke test", "", "| Model | Works | Config | Connect | First audio (typed) | First audio (spoken) | Phantom turn from noise |",
                "| --- | --- | --- | --- | --- | --- | --- |"]
        for r in json.loads(smoke[-1].read_text()):
            t, a, n = r.get("text_turn") or {}, r.get("audio_turn") or {}, r.get("noise_only") or {}
            out.append(f"| `{r['model']}` | {'yes' if r.get('works') else 'no'} | {r.get('config', '–')} | "
                       f"{fmt_ms(r.get('connect_ms'))} | {fmt_ms(t.get('first_audio_ms'))} | "
                       f"{fmt_ms(a.get('first_audio_ms'))} | {n.get('phantom_turn', '–')} |")
        out.append("")
    evals = sorted(results.glob("results_ci-*.json"))
    if evals:
        out += ["## Task benchmark", "",
                "Runs labelled `ci-human-*` use the team's own recordings (eval/audio_human); all other spoken runs use "
                "synthetic TTS and are functional checks, not benchmark claims.", "",
                "| Run | Passed | Success (95% CI) | First audio p50 / p90 | Safety violations |",
                "| --- | --- | --- | --- | --- |"]
        failures = []
        for f in evals:
            d = json.loads(f.read_text())
            s = d["summary"]
            out.append(f"| {s['label']} | {s['passed']}/{s['total']} | {s['success']:.0%} "
                       f"({s['ci95'][0]:.0%}–{s['ci95'][1]:.0%}) | {fmt_ms(s.get('first_audio_p50_ms'))} / "
                       f"{fmt_ms(s.get('first_audio_p90_ms'))} | {', '.join(s.get('safety_violations') or []) or 'none'} |")
            if s.get("strata"):
                for field, groups in s["strata"].items():
                    for name, group in groups.items():
                        lo, hi = group["ci95"]
                        out.append(f"| {s['label']} · {field}:{name} | {group['passed']}/{group['total']} | {group['passed']/group['total']:.0%} ({lo:.0%}–{hi:.0%}) | – | see raw rows |")
            failures += [f"- {s['label']} · `{r['task']}`: {'; '.join(r['why'])}" for r in d["results"] if not r["ok"]]
        out.append("")
        if failures:
            out += ["<details><summary>Failed tasks</summary>", "", *failures, "", "</details>", ""]
    scn = results / "results_scenarios.json"
    if scn.is_file():
        d = json.loads(scn.read_text())
        out += ["## Scenarios", "", "| Scenario | Result | Details |", "| --- | --- | --- |"]
        for name, r in d["scenarios"].items():
            details = {k: v for k, v in r.items() if k not in ("ok", "why")}
            out.append(f"| {name} | {'pass' if r['ok'] else 'FAIL'} | {r.get('why') or json.dumps(details)} |")
        out += ["", f"**Safety violations:** {', '.join(d['safety_violations']) or 'none'}", ""]
    br = results / "results_browser.json"
    if br.is_file():
        d = json.loads(br.read_text())
        out += ["## Browser end-to-end (headless Chromium, WAV as microphone)", "", "| Check | Result | Details |",
                "| --- | --- | --- |"]
        for name, r in d["browser"].items():
            details = {k: v for k, v in r.items() if k not in ("ok", "why")}
            out.append(f"| {name} | {'pass' if r['ok'] else 'FAIL'} | {r.get('why') or json.dumps(details, ensure_ascii=False)} |")
        out.append("")
    gate = results / "release_gate.json"
    if gate.is_file():
        from release_gate import render as render_gate
        out += [render_gate(json.loads(gate.read_text())), ""]
    if len(out) == 2:
        out.append("No results were produced.")
    return "\n".join(out)


if __name__ == "__main__":
    sys.stdout.write(render() + "\n")
