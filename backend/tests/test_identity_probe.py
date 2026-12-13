"""Offline unit checks for the paid diagnostic's input validation and evidence."""
import json
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"eval"))
import identity_probe as probe


def test_audio_format_and_level(tmp_path):
    wav=tmp_path/"test.wav"
    samples=.4*np.sin(np.arange(16000)*.04)
    sf.write(wav,samples,16000,subtype="PCM_16")
    stats=probe.audio_stats(wav)
    assert stats["duration_s"]==1 and stats["channels"]==1
    assert .39<stats["peak"]<.41 and len(stats["sha256"])==64
    sf.write(wav,np.zeros(16000),16000,subtype="PCM_16")
    with pytest.raises(ValueError,match="silent"):
        probe.audio_stats(wav)
    sf.write(wav,samples,24000,subtype="PCM_16")
    with pytest.raises(ValueError,match="format"):
        probe.audio_stats(wav)


def test_cache_requires_matching_synthetic_provenance(tmp_path,monkeypatch):
    wav=tmp_path/"audio_tts"/"anc-priya-hrp"/"0.wav"
    wav.parent.mkdir(parents=True)
    monkeypatch.setattr(probe,"CACHE",wav)
    assert probe.cached_source("fixture") is None
    wav.touch()
    (wav.parent.parent/".complete").write_text("gemini:fixture")
    wav.with_suffix(".json").write_text(json.dumps({"source":"tts:gemini:fixture","text":"fixture"}))
    assert probe.cached_source("fixture")=="gemini:fixture"
    assert probe.cached_source("different") is None
    wav.with_suffix(".json").write_text(json.dumps({"source":"tts:espeak-ng","text":"fixture"}))
    assert probe.cached_source("fixture") is None


def test_event_summary_excludes_raw_arguments_and_resume_handles():
    events=[(1,{"type":"transcript","role":"user","text":"synthetic"}),
            (2,{"type":"tool","name":"get_beneficiary_history","args":{"query":"private-example"},
                "result":{"ok":True,"identity_verified":True,"history":"private-history"}}),
            (3,{"type":"resume_handle","handle":"private-handle"}),
            (4,{"type":"audio"}),(5,{"type":"turn_complete"})]
    result=probe.event_summary(events)
    assert result["tools"]==[{"name":"get_beneficiary_history","ok":True,"identity_verified":True}]
    assert result["browser_audio_frames"]==result["browser_turn_complete"]==1
    assert "private-" not in json.dumps(result)
