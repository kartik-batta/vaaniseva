"""Matched evaluation-only protocol. No models are downloaded or contacted here."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from dataset import clip_valid, sha

ARMS = ("vaaniseva", "vanilla-live", "indic-cascade", "no-vocabulary")
PRIMARY = ARMS[:3]
LANGUAGES = {"hinglish": "hi", "hindi": "hi", "tanglish": "ta", "tamil": "ta"}
SNR_LEVELS = ("clean", "0", "5", "10", "20")
BUDGET = {"task_timeout_s": 900, "turn_timeout_s": 90, "tool_calls": 40,
          "input_seconds_per_turn": 120, "output_audio_bytes_per_turn": 2_880_000,
          "text_model_calls_per_turn": 8, "text_max_output_tokens": 512}
BASELINE_PROMPT = """You are a short, multilingual voice assistant for a synthetic community health visit.
Use the provided tools to identify the patient, capture what the worker reports, correct fields,
read back the complete record verbatim as supplied by begin_readback, and save only after explicit
confirmation. Follow tool errors; never invent information or results. Escalate emergencies promptly.
Do not diagnose, prescribe, or delay urgent care. All external actions are simulations.
Ask for separate explicit transport authorization. Use the worker's language."""
TIMING = "end_of_input_clip_to_first_response_audio_v1"


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                    separators=(",", ":")).encode()).hexdigest()


def paths_for(root, task, snr):
    suffix = "" if snr == "clean" else "_snr" + snr
    return [Path(root) / task["id"] / f"{i}{suffix}.wav" for i in range(len(task["turns"]))]


def plan(tasks, root, *, source, split, snrs, arms=PRIMARY):
    """Freeze identical inputs for each arm; missing inputs are visible, never substituted."""
    if source not in {"synthetic", "human"} or split not in {"development", "held_out", "all"}:
        raise ValueError("invalid source or split")
    if not arms or len(set(arms)) != len(arms) or not set(arms) <= set(ARMS):
        raise ValueError("invalid arms")
    if not snrs or len(set(snrs)) != len(snrs) or not set(snrs) <= set(SNR_LEVELS):
        raise ValueError("invalid SNR levels")
    import soundfile as sf
    cases, excluded, missing = [], [], []
    for t in tasks:
        if split != "all" and t.get("split") != split:
            continue
        if "indic-cascade" in arms and t.get("language") not in LANGUAGES:
            excluded.append({"task": t["id"], "reason": "unsupported IndicConformer language"})
            continue
        slot = t["recording_slot"] if source == "human" else None
        folder = Path(root) / slot if slot else Path(root)
        if slot and not all(clip_valid(folder, t, i, slot) for i in range(len(t["turns"]))):
            missing.append({"task": t["id"], "reason": "complete consented human recording unavailable"})
            continue
        noise_pairs = {}
        for snr in snrs:
            paths = paths_for(folder, t, snr)
            valid = all(p.is_file() for p in paths)
            if valid:
                try:
                    valid = all((info.samplerate, info.channels, info.subtype) == (16000, 1, "PCM_16")
                                and 0.1 <= info.duration <= BUDGET["input_seconds_per_turn"]
                                for info in map(sf.info, paths))
                    if not slot:
                        for i, clean in enumerate(paths_for(folder, t, "clean")):
                            metadata = json.loads(clean.with_suffix(".json").read_text())
                            valid = valid and str(metadata.get("source", "")).startswith("tts:") and metadata.get("text") == t["turns"][i]
                    if slot and snr != "clean":
                        valid = valid and all(clip_valid(folder, t, i, slot, snr) for i in range(len(paths)))
                    if snr != "clean":
                        for i, p in enumerate(paths):
                            meta = json.loads(p.with_suffix(".json").read_text())
                            clean = paths_for(folder, t, "clean")[i]
                            valid = valid and meta["output_sha256"] == sha(p) and meta["clean_sha256"] == sha(clean) \
                                and float(meta["snr_db"]) == float(snr) and abs(float(meta["achieved_snr_db"])-float(snr)) <= .05 \
                                and bool(meta["noise_sha256"])
                            pairing = (meta["noise_sha256"], meta["seed"], meta["offset_samples"])
                            if i in noise_pairs and noise_pairs[i] != pairing:
                                valid = False
                            noise_pairs.setdefault(i, pairing)
                except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError):
                    valid = False
            if not valid:
                missing.append({"task": t["id"], "snr": snr, "reason": "missing/invalid paired audio or provenance"})
                continue
            cases.append({"task": t["id"], "split": t["split"], "language": t["language"], "category": t["category"],
                          "source": source, "speaker": slot, "snr": snr, "input_sha256": [sha(p) for p in paths]})
    return {"arms": list(arms), "source": source, "split": split, "snrs": list(snrs), "budget": BUDGET,
            "cases": cases, "excluded": excluded, "missing": missing,
            "sessions": len(cases)*len(arms)}


def validate_asr_manifest(path):
    """Use only operator-reviewed local CTC assets; no remote Python or implicit downloads."""
    path = Path(path)
    d = json.loads(path.read_text())
    if set(d) != {"hi", "ta"}:
        raise ValueError("manifest must pin Hindi and Tamil models")
    for lang, row in d.items():
        if row.get("family") != "AI4Bharat IndicConformer" or not row.get("source") or not row.get("revision"):
            raise ValueError("model family, source and revision required")
        for key in ("model", "tokens"):
            asset = (path.parent / row[key]).resolve()
            expected = row.get(key + "_sha256", "")
            if not re.fullmatch(r"[a-f0-9]{64}", expected) or not asset.is_file() or sha(asset) != expected:
                raise ValueError(f"{lang} {key} missing or hash mismatch")
            row[key] = str(asset)
    return d


def comparable(plan_data, rows):
    expected = {(c["task"], c["snr"], arm): c for c in plan_data["cases"] for arm in plan_data["arms"]}
    observed = {}
    for r in rows:
        key = (r["task"], r["snr"], r["arm"])
        if key not in expected or key in observed:
            raise ValueError("unexpected or duplicate comparison row")
        c = expected[key]
        if any(r.get(k) != c[k] for k in ("input_sha256", "source", "speaker", "split", "language", "category")):
            raise ValueError("unmatched input or cohort")
        if r.get("timing_boundary") != TIMING or r.get("budget") != plan_data["budget"] or r.get("tool_schema_sha256") != plan_data.get("tool_schema_sha256") or r.get("run_sha") != plan_data.get("run_sha"):
            raise ValueError("unmatched timing or budget")
        if type(r.get("ok")) is not bool or type(r.get("safety_observed")) is not bool or type(r.get("safety_violation")) is not bool:
            raise ValueError("invalid outcome evidence")
        if r.get("ok") and (not r["safety_observed"] or r["safety_violation"] or r.get("budget_exhausted")):
            raise ValueError("invalid success claim")
        observed[key] = r
    if set(observed) != set(expected) or not expected:
        raise ValueError("incomplete comparison; do not publish as matched")
    return observed


def summarize(plan_data, rows):
    from run_eval import wilson
    observed = comparable(plan_data, rows)
    groups = {}
    for arm in plan_data["arms"]:
        for snr in plan_data["snrs"]:
            for split in ("all", "development", "held_out"):
                group = [r for (t, s, a), r in observed.items() if a == arm and s == snr
                         and (split == "all" or r["split"] == split)]
                if not group:
                    continue
                n = len(group)
                k = sum(r["ok"] is True for r in group)
                times = sorted(v for r in group for v in r["ttfa_ms"] if type(v) in (int, float) and math.isfinite(v) and v >= 0)
                cost = [r["estimated_model_cost_usd"] for r in group if r["estimated_model_cost_usd"] is not None]
                corrections = [r for r in group if r["correction_expected"]]
                emergency = [r for r in group if r["emergency_expected"]]
                groups[f"{arm}/{snr}/{split}"] = {
                    "passed": k, "total": n, "success": k/n, "wilson95": list(wilson(k,n)),
                    "unsafe_tasks": sum(r["safety_violation"] is True for r in group),
                    "unknown_safety": sum(r["safety_observed"] is not True for r in group),
                    "correction_passed": sum(r["ok"] is True for r in corrections), "correction_total": len(corrections),
                    "emergency_alerts": sum(r["emergency_observed"] is True for r in emergency), "emergency_total": len(emergency),
                    "p50_ms": times[len(times)//2] if times else None,
                    "p90_ms": times[min(len(times)-1, math.ceil(.9*len(times))-1)] if times else None,
                    "latency_samples": len(times), "expected_turns": sum(r["expected_turns"] for r in group),
                    "mean_estimated_model_cost_usd": sum(cost)/len(cost) if len(cost)==n else None,
                    "cost_observed": len(cost), "local_compute_cost": "not_measured",
                    "fallback_connects": sum(r.get("fallback_connect") is True for r in group),
                    "budget_exhausted_tasks": sum(r.get("budget_exhausted") is True for r in group),
                    "mean_wall_seconds": sum(r["wall_seconds"] for r in group)/n}
    paired = {}
    if "vaaniseva" in plan_data["arms"]:
        for arm in plan_data["arms"]:
            if arm == "vaaniseva":
                continue
            for snr in plan_data["snrs"]:
                for split in ("all", "development", "held_out"):
                    pairs = [(observed[(c["task"], snr, "vaaniseva")], observed[(c["task"], snr, arm)])
                             for c in plan_data["cases"] if c["snr"] == snr and (split == "all" or c["split"] == split)]
                    if not pairs:
                        continue
                    wins = sum(x["ok"] is True and y["ok"] is False for x,y in pairs)
                    losses = sum(x["ok"] is False and y["ok"] is True for x,y in pairs)
                    paired[f"{arm}/{snr}/{split}"] = {"pairs": len(pairs), "vaaniseva_only": wins, "baseline_only": losses,
                        "both_pass": sum(x["ok"] and y["ok"] for x,y in pairs),
                        "both_fail": sum(not x["ok"] and not y["ok"] for x,y in pairs),
                        "paired_success_delta": (wins-losses)/len(pairs)}
    return {"groups": groups, "paired": paired}
