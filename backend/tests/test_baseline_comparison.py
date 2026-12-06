"""No real ASR weights, Gemini API calls or human recordings in CI."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest
import soundfile as sf
from google.genai import types

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
import baseline_protocol as bp
import baseline_adapters as ba
import compare_baselines as cb
from dataset import load_tasks, sha
from make_noisy_set import generate
from app.config import Settings
from app.store import Store
from app.live_bridge import build_config


def fixture_task(root, language="hinglish"):
    task = {"id":"case", "language":language,"category":"routine","split":"held_out","turns":["script"],
            "recording_slot":"held-01","expect":{"beneficiary_id":"ben-5102","saved":False}}
    folder=root/"case"
    folder.mkdir(parents=True,exist_ok=True)
    wav=folder/"0.wav"
    sf.write(wav,.2*np.sin(np.arange(3200)*.12),16000,subtype="PCM_16")
    wav.with_suffix(".json").write_text(json.dumps({"source":"tts:fixture","text":"script"}))
    return task


def test_common_cohort_language_coverage():
    tasks=load_tasks()
    assert sum(t["language"] in bp.LANGUAGES for t in tasks)==30
    assert sum(t["language"] in bp.LANGUAGES and t["split"]=="held_out" for t in tasks)==15


def test_plan_hashes_all_arms_and_noise(tmp_path):
    task=fixture_task(tmp_path)
    noise=tmp_path/"noise.wav"
    sf.write(noise,np.random.default_rng(2).normal(0,.04,16000),16000)
    generate(tmp_path,noise,[10],7)
    p=bp.plan([task],tmp_path,source="synthetic",split="all",snrs=["clean","10"])
    assert p["sessions"]==6 and not p["missing"]
    assert p["cases"][0]["input_sha256"]==[sha(tmp_path/"case"/"0.wav")]
    (tmp_path/"case"/"0_snr10.json").write_text("{}")
    p=bp.plan([task],tmp_path,source="synthetic",split="all",snrs=["clean","10"])
    assert p["sessions"]==3 and len(p["missing"])==1


def test_english_excluded_only_in_cascade_cohort(tmp_path):
    t=fixture_task(tmp_path,"english")
    p=bp.plan([t],tmp_path,source="synthetic",split="all",snrs=["clean"])
    assert p["sessions"]==0 and len(p["excluded"])==1
    p=bp.plan([t],tmp_path,source="synthetic",split="all",snrs=["clean"],arms=["vaaniseva","vanilla-live"])
    assert p["sessions"]==2 and not p["excluded"]


def test_unconsented_human_not_substituted(tmp_path):
    t=fixture_task(tmp_path/"held-01")
    p=bp.plan([t],tmp_path,source="human",split="all",snrs=["clean"])
    assert not p["cases"] and p["missing"]


def test_model_manifest_hashes(tmp_path):
    m={}
    for lang in ("hi","ta"):
        model=tmp_path/(lang+".onnx")
        model.write_bytes(b"fixture-not-real-weights")
        tok=tmp_path/(lang+".txt")
        tok.write_text("fixture")
        m[lang]={"family":"AI4Bharat IndicConformer","source":"fixture","revision":"fixture",
                 "model":model.name,"model_sha256":sha(model),"tokens":tok.name,"tokens_sha256":sha(tok)}
    path=tmp_path/"manifest.json"
    path.write_text(json.dumps(m))
    assert bp.validate_asr_manifest(path)["hi"]["model"]==str(tmp_path/"hi.onnx")
    (tmp_path/"hi.onnx").write_bytes(b"tampered")
    with pytest.raises(ValueError,match="hash mismatch"):
        bp.validate_asr_manifest(path)


def test_comparison_refuses_unmatched_or_missing_rows(tmp_path):
    t=fixture_task(tmp_path)
    plan=bp.plan([t],tmp_path,source="synthetic",split="all",snrs=["clean"])
    rows=[{**plan["cases"][0],"arm":a,"timing_boundary":bp.TIMING,"budget":bp.BUDGET,
           "ok":a=="vaaniseva","safety_observed":True,"safety_violation":False,
           "ttfa_ms":[700],"estimated_model_cost_usd":.01,"correction_expected":False,
           "emergency_expected":False,"expected_turns":1,"wall_seconds":2} for a in plan["arms"]]
    report=bp.summarize(plan,rows)
    assert report["paired"]["vanilla-live/clean/held_out"]["paired_success_delta"]==1
    assert report["groups"]["vaaniseva/clean/all"]["mean_estimated_model_cost_usd"]==.01
    with pytest.raises(ValueError,match="incomplete"):
        bp.summarize(plan,rows[:-1])
    with pytest.raises(ValueError,match="unmatched"):
        bp.summarize(plan,[{**rows[0],"input_sha256":["wrong"]},*rows[1:]])
    with pytest.raises(ValueError,match="duplicate"):
        bp.summarize(plan,rows+[rows[0]])


def test_native_config_changes_only_vocabulary_and_language():
    s=Settings(api_key="fixture",custom_vocabulary=True)
    t={"language":"hinglish"}
    full=ba.arm_settings(s,t,"vaaniseva")
    base=ba.arm_settings(s,t,"vanilla-live")
    assert full.custom_vocabulary and not base.custom_vocabulary
    assert full.model==base.model and full.voice==base.voice and full.silence_ms==base.silence_ms
    assert build_config(full).tools==build_config(base).tools


async def test_shared_tool_budget_and_safety(tmp_path,monkeypatch):
    router=ba.BudgetRouter(Store(tmp_path))
    assert not (await router.call("save_visit",{"confirmed":True}))["ok"]
    assert not (await router.call("unknown",{}))["ok"]
    monkeypatch.setitem(bp.BUDGET,"tool_calls",2)
    assert not (await router.call("get_beneficiary_history",{"query":"Meena Kumari MCP 5102"}))["ok"]
    assert router.budget_exhausted and not router.store.visits


async def test_text_cascade_calls_shared_router_not_reference_script(tmp_path):
    router=ba.BudgetRouter(Store(tmp_path))
    requests=[]
    replies=[
        types.Content(role="model",parts=[types.Part.from_function_call(name="get_beneficiary_history",args={"query":"Meena Kumari MCP 5102"})]),
        types.Content(role="model",parts=[types.Part.from_text(text="Please report the measurements.")])]
    async def generate_content(**kwargs):
        requests.append(kwargs)
        return NS(candidates=[NS(content=replies.pop(0))],
                  usage_metadata=NS(prompt_token_count=100,candidates_token_count=10,thoughts_token_count=2))
    client=NS(aio=NS(models=NS(generate_content=generate_content)))
    async def tts(text,lang):
        assert text=="Please report the measurements."
        return b"\x01\x00"*100
    ev={"tokens":{"text_in":0,"text_out":0},"usage_events":0,"missing_usage":False}
    history=[]
    await ba.text_turn(client,"fixture-model",history,router,"Meena Kumari MCP 5102",ev,{}, "hi",tts)
    assert router.identity_verified and not router.store.visits
    assert requests[0]["config"].automatic_function_calling.disable
    assert history[0].parts[0].text=="Meena Kumari MCP 5102"
    assert ev["tokens"]=={"text_in":200,"text_out":24}


async def test_fake_cascade_cannot_falsely_claim_success(tmp_path):
    t=fixture_task(tmp_path)
    async def fake(router,task,paths,settings,asr,text_model,rates,evidence):
        # Does not perform identity or consent; failed save is observed, not counted as a write.
        await router.call("save_visit",{"confirmed":True})
        evidence["timings"]=[None]
    out,ev=await ba.execute(t,[tmp_path/"case"/"0.wav"],"indic-cascade",Settings(api_key="fixture"),cascade_fn=fake)
    plan=bp.plan([t],tmp_path,source="synthetic",split="all",snrs=["clean"])
    plan.update(run_sha="fixture",tool_schema_sha256="fixture")
    row=cb.row_from_result(plan["cases"][0],t,"indic-cascade",out,ev,plan)
    assert not row["ok"] and not row["safety_violation"] and row["safety_observed"]


def test_rate_file_no_guessed_prices(tmp_path):
    path=tmp_path/"rates.json"
    path.write_text(json.dumps({"live":{"audio_in":1,"audio_out":2,"text_in":1,"text_out":2},
                               "text":{"text_in":1,"text_out":2},"source":"fixture","as_of":"fixture"}))
    assert cb.check_rates(path)["live"]["audio_in"]==1
    path.write_text("{}")
    with pytest.raises((ValueError,KeyError)):
        cb.check_rates(path)
