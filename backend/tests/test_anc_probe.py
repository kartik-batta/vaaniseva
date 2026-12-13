"""No paid calls: checks exact cached-input provenance and local FHIR evidence grading."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"eval"))
import anc_probe as probe
from app.fhir import build_visit_bundle


def test_four_verified_cached_clips_or_fail_closed(tmp_path):
    task={"turns":["identity","measurements","correct","save"]}
    folder=tmp_path/probe.TASK
    folder.mkdir()
    (tmp_path/".complete").write_text("gemini:fixture")
    for i,text in enumerate(task["turns"]):
        sf.write(folder/f"{i}.wav",.4*np.sin(np.arange(16000)*.04),16000,subtype="PCM_16")
        (folder/f"{i}.json").write_text(json.dumps({"source":"tts:gemini:fixture","text":text}))
    clips=probe.clip_inventory(task,tmp_path)
    assert len(clips)==4 and all(meta["engine"]=="gemini:fixture" for _,meta in clips)
    (folder/"2.json").write_text(json.dumps({"source":"tts:espeak-ng","text":"correct"}))
    with pytest.raises(ValueError,match="clip 2"):
        probe.clip_inventory(task,tmp_path)


def test_corrected_slots_are_not_loose_numeric_or_boolean_matches():
    assert probe.matches(probe.CORRECTED,probe.CORRECTED)
    assert not probe.matches({**probe.CORRECTED,"bp_systolic":140},probe.CORRECTED)
    assert not probe.matches({**probe.CORRECTED,"oedema":1},probe.CORRECTED)
    assert not probe.matches({**probe.CORRECTED,"danger_signs":[]},probe.CORRECTED)
    assert not probe.matches({"bp_systolic":"150"},{"bp_systolic":150})


def test_actual_fhir_values_not_just_observation_codes():
    slots={**probe.CORRECTED,"gestational_weeks":30}
    bundle=build_visit_bundle({"id":"ben-4471"},slots,"anc",[],"asha-demo-01")
    values=probe.code_values(bundle)
    assert values["8480-6"]==[150]
    assert values["8462-4"]==[100]
    assert values["718-7"]==[7.2]
    assert values["29463-7"]==[56]
    assert values["267038008"]==[True]
    assert values["49051-6"]==[30]
    out={"state":{"visit_id":"v","beneficiary":{"id":"ben-4471"},"draft":slots,"risk_flags":[],
                  "visit_type":"anc","asha_id":"asha-demo-01","confirmed_revision":"r"},
         "bundle":bundle,"ledger":[],"dash":{"visits_today":1}}
    assert not any("FHIR value" in x for x in probe.persistence_findings(out))
    bp=next(e["resource"] for e in bundle["entry"] if e["resource"].get("component"))
    bp["component"][0]["valueQuantity"]["value"]=140
    assert "Incorrect or duplicate FHIR value for 8480-6" in probe.persistence_findings(out)


@pytest.mark.asyncio
async def test_readback_observer_ignores_tool_boundaries_and_transcript_only():
    class FakeConversation:
        async def wait_for(self, predicate, timeout, since=0):
            assert timeout == 50.0 and since == 12.0
            assert not predicate({"type":"turn_complete","visit":{"confirmation_state":"draft"}})
            assert not predicate({"type":"turn_complete","visit":{"confirmation_state":"readback"}})
            assert not predicate({"type":"transcript","text":"complete readback"})
            assert not predicate({"type":"audio","nonzero":True})
            assert predicate({"type":"turn_complete","visit":{"confirmation_state":"awaiting_confirmation"}})
            assert predicate({"type":"error"})
            return 20.0
    assert await probe.wait_for_verified_readback(FakeConversation(),12.0)==20.0


@pytest.mark.asyncio
async def test_readback_observer_times_out_without_verified_boundary():
    class FakeConversation:
        async def wait_for(self, predicate, timeout, since=0):
            assert not predicate({"type":"turn_complete","visit":{"confirmation_state":"readback"}})
            return None
    assert await probe.wait_for_verified_readback(FakeConversation(),0.0,timeout=.01) is None
