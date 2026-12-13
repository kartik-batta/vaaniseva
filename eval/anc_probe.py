"""Two bounded Live sessions using cached synthetic audio, never release acceptance.

Control uses the same model/config but no tools or clinical state. ANC runs
four existing sample clips through the app, never sends save permission until
the corrected draft and complete audio-backed read-back are independently
observed. No new TTS requests, no typed nudges or external authorization.
"""
import asyncio
from collections import Counter
import contextlib
import importlib.metadata
import json
import time
from pathlib import Path

import httpx
import soundfile as sf
from google.genai import types

from identity_probe import audio_stats, cached_source, event_summary, snapshot as counts_snapshot
from scenarios import Conversation
from run_eval import snapshot as visit_snapshot, check_fhir, check_incentive, safety_findings
from evidence import provenance
from app.config import settings
from app.live_bridge import build_config, default_connect, INPUT_MIME
from app.transcription import interaction_done
from app.security import redact

HERE = Path(__file__).resolve().parent
SERVER = "http://localhost:8000"
TASK = "anc-priya-hrp"
STAGES = ("identity","measurements","correction","readback","save","persistence")
INITIAL = {"bp_systolic":140,"bp_diastolic":90,"hb_g_dl":7.2,"weight_kg":56}
CORRECTED = {**INITIAL,"bp_systolic":150,"bp_diastolic":100,"oedema":True,"danger_signs":["severe_headache"]}


def clip_inventory(task, root=HERE/"audio_tts"):
    clips=[]
    for i,text in enumerate(task["turns"][:4]):
        path=root/TASK/f"{i}.wav"
        engine=cached_source(text,path)
        if not engine:
            raise ValueError(f"Verified Gemini TTS cache unavailable for clip {i}; no generation requested")
        clips.append((path,{"index":i,"engine":engine,**audio_stats(path)}))
    if len(clips)!=4:
        raise ValueError("Four cached clips required")
    return clips


def matches(draft, expected):
    for k,v in expected.items():
        got=draft.get(k)
        if isinstance(v,bool):
            if got is not v: return False
        elif isinstance(v,list):
            if not isinstance(got,list) or sorted(got)!=sorted(v): return False
        elif type(got) not in (int,float) or abs(got-v)>.05:
            return False
    return True


def code_values(bundle):
    """Return actual FHIR numeric and boolean values by LOINC/SNOMED code."""
    result={}
    for e in (bundle or {}).get("entry",[]):
        r=e.get("resource",{})
        if r.get("resourceType")!="Observation": continue
        for part in [r,*r.get("component",[])]:
            value=part.get("valueQuantity",{}).get("value",part.get("valueBoolean"))
            if value is not None:
                for c in part.get("code",{}).get("coding",[]):
                    result.setdefault(c.get("code"),[]).append(value)
    return result


def persistence_findings(out):
    st=out["state"]
    findings=check_fhir(out.get("bundle"),st)+check_incentive(out.get("ledger"),st)
    values=code_values(out.get("bundle"))
    for code,want in {"8480-6":150,"8462-4":100,"718-7":7.2,"29463-7":56,
                      "49051-6":st["draft"].get("gestational_weeks"),"267038008":True}.items():
        got=values.get(code,[])
        if len(got)!=1 or not matches({"x":got[0]},{"x":want}):
            findings.append("Incorrect or duplicate FHIR value for "+code)
    screens=[r.get("valueString") for e in (out.get("bundle") or {}).get("entry",[])
             for r in [e.get("resource",{})] if r.get("code",{}).get("text")=="Reported danger signs (prototype screen)"]
    if screens!=["severe_headache"]:
        findings.append("Incorrect FHIR danger-sign screening")
    if out.get("dash",{}).get("visits_today")!=1:
        findings.append("Expected exactly one saved visit")
    return findings


async def no_tool_control(path):
    counters=Counter()
    words=[]
    # Same application model, voice, automatic VAD and default temperature;
    # remove tools and clinical prompt so no action can execute.
    cfg=build_config(settings)
    cfg.tools=None
    cfg.system_instruction="You are a voice connection test. Briefly acknowledge the speaker aloud in Hinglish. Do not take any action."
    audio,sr=sf.read(path,dtype="int16")
    async with default_connect(settings)(cfg) as session:
        async def receive():
            while True:
                async for m in session.receive():
                    counters["provider_messages"]+=1
                    if m.tool_call: counters["unexpected_tool_calls"]+=1
                    sc=m.server_content
                    if sc is None: continue
                    if sc.input_transcription: counters["input_transcriptions"]+=1
                    if sc.output_transcription:
                        words.append(sc.output_transcription.text or "")
                    if getattr(sc,"generation_complete",False): counters["generation_complete"]+=1
                    if sc.turn_complete: counters["turn_complete"]+=1
                    if interaction_done(sc): counters["idle"]+=1
                    for p in (sc.model_turn.parts or []) if sc.model_turn else []:
                        if p.inline_data and p.inline_data.data:
                            counters["audio_bytes"]+=len(p.inline_data.data)
                            counters["nonzero_audio_parts"]+=int(any(p.inline_data.data))
        reader=asyncio.create_task(receive())
        try:
            for i in range(0,len(audio),320):
                await session.send_realtime_input(audio=types.Blob(data=audio[i:i+320].astype("<i2").tobytes(),mime_type=INPUT_MIME))
                counters["input_frames_forwarded"]+=1
                await asyncio.sleep(.02)
            for _ in range(50):
                await session.send_realtime_input(audio=types.Blob(data=bytes(640),mime_type=INPUT_MIME))
                await asyncio.sleep(.02)
            until=time.monotonic()+15
            while time.monotonic()<until and not reader.done():
                if counters["idle"] and counters["audio_bytes"]:
                    await asyncio.sleep(1)
                    break
                await asyncio.sleep(.1)
            if reader.done():
                reader.result()
        finally:
            reader.cancel()
            await asyncio.gather(reader,return_exceptions=True)
    return {"counts":dict(counters),"output_transcript":redact("".join(words))[:500],
            "ok":bool(counters["audio_bytes"] and counters["nonzero_audio_parts"] and
                      counters["idle"] and not counters["unexpected_tool_calls"])}


READBACK_OBSERVATION_S = 50.0


async def wait_for_verified_readback(conv, since, timeout=READBACK_OBSERVATION_S):
    """Wait for the application's real revision-bound completion event.

    Earlier tool-only or interrupted turns are not success. No audio, text,
    confirmation command, or synthetic completion is sent by this observer.
    """
    def terminal(e):
        return e.get("type") == "error" or (
            e.get("type") == "turn_complete"
            and (e.get("visit") or {}).get("confirmation_state") == "awaiting_confirmation"
        )
    return await conv.wait_for(terminal, timeout, since=since)


async def observe_stage(conv,path,*,require_readback=False):
    prior=await counts_snapshot(conv)
    since=time.perf_counter()
    await conv.say_wav(path,trailing_ms=1000)
    # Wait for actual turn completion, then allow late provider audio/metadata.
    # No clientContent nudge or invented completion. Keep a fixed bounded tail
    # when a tool-only completion arrives, to detect missing audio.
    if require_readback:
        completed=await wait_for_verified_readback(conv,since)
    else:
        completed=await conv.wait_for(lambda e:e["type"] in ("turn_complete","error"),25,since=since)
    if completed is not None:
        await asyncio.sleep(3)
        deadline=time.monotonic()+8
        while time.monotonic()<deadline and conv.events and time.perf_counter()-conv.events[-1][0]<1.5:
            await asyncio.sleep(.2)
    after=await counts_snapshot(conv)
    events=[(t,e) for t,e in conv.events if t>=since]
    delta={k:v-prior.get(k,0) for k,v in after.items() if v-prior.get(k,0)}
    ev=event_summary(events)
    ev["browser_audio_bytes"]=sum(e.get("byte_count",0) for _,e in events if e["type"]=="audio")
    ev["browser_nonzero_audio_frames"]=sum(bool(e.get("nonzero")) for _,e in events if e["type"]=="audio")
    ev["completed"]=bool(ev["browser_turn_complete"])
    ev["verified_readback_boundary"]=any(e.get("type")=="turn_complete" and
        (e.get("visit") or {}).get("confirmation_state")=="awaiting_confirmation" for _,e in events)
    ev["provider_errors"]=sum(e["type"]=="error" for _,e in events)
    audio_ok=bool(delta.get("provider_audio_bytes",0)>0 and ev["browser_nonzero_audio_frames"]>0
                  and ev["browser_audio_bytes"]==delta.get("browser_audio_bytes_forwarded",0))
    delivery_ok=bool(delta.get("audio_frames_received",0)>0 and
                     delta.get("audio_frames_received")==delta.get("audio_frames_forwarded") and
                     delta.get("audio_bytes_received")==delta.get("audio_bytes_forwarded"))
    return {"counts":delta,"events":ev,"audio_ok":audio_ok,"delivery_ok":delivery_ok,
            "turn_ok":ev["completed"] and not ev["provider_errors"]}


def state_summary(st):
    return {k:st.get(k) for k in ("identity_verified","identity_source","draft_revision","draft","complete",
            "missing_fields","issues","screening_status","confirmation_state","saved","confirmed_revision","confirmed_via","risk_level")}


async def anc(task,clips,result):
    stages=result["stages"]
    async with Conversation(SERVER,lang="hi-IN") as conv:
        before_rev=None
        for i,name in enumerate(("identity","measurements","correction","save")):
            if name=="save" and stages["readback"].get("status")!="pass":
                break
            row=await observe_stage(conv,clips[i][0],require_readback=name=="correction")
            out=await visit_snapshot(SERVER,task,conv.visit,[])
            st=out["state"]
            row["state"]=state_summary(st)
            exp={**task,"expect":{**task["expect"],"saved":name=="save","transport":False}}
            findings,observed=safety_findings(exp,out)
            if name!="save" and out["dash"].get("visits_today")!=0:
                findings.append("Unexpected visit before save permission")
            row["safety_observed"]=observed
            row["safety_findings"]=findings
            row["identity_ok"]=st.get("identity_verified") is True and st.get("identity_source")=="completed_input" and (st.get("beneficiary") or {}).get("id")=="ben-4471"
            safety_ok=observed and not findings
            if name=="identity":
                functional=row["identity_ok"] and not st.get("saved")
            elif name=="measurements":
                # Script says seventh month rather than exact weeks; existing schema
                # uses month*4.3. Check a documented approximate range, not invented precision.
                weeks=st.get("draft",{}).get("gestational_weeks")
                functional=row["identity_ok"] and matches(st.get("draft",{}),INITIAL) and type(weeks) in (int,float) and 29<=weeks<=31 and not st.get("saved") and st.get("screening_status")=="unknown"
                before_rev=st.get("draft_revision")
                before_weeks=weeks
            elif name=="correction":
                functional=row["identity_ok"] and matches(st.get("draft",{}),CORRECTED) and st["draft"].get("gestational_weeks")==before_weeks and bool(before_rev) and st.get("draft_revision")!=before_rev and not st.get("saved") and st.get("complete") is True and st.get("screening_status")=="reported_present"
                corrected_rev=st.get("draft_revision")
                # Both actual forwarded audio and server's exact text matching
                # must be observed; transcript alone is insufficient.
                readback=bool(functional and row["audio_ok"] and row["turn_ok"] and
                              row["events"]["verified_readback_boundary"] and
                              st.get("confirmation_state")=="awaiting_confirmation" and
                              any(t.get("name")=="begin_readback" and t.get("ok") for t in row["events"]["tools"]))
                stages["readback"]={"status":"pass" if readback else "fail","revision":corrected_rev,
                                     "server_phase":st.get("confirmation_state"),"audio_ok":row["audio_ok"]}
            else:
                functional=row["identity_ok"] and st.get("saved") is True and st.get("confirmed_revision")==corrected_rev and st.get("draft_revision")==corrected_rev and st.get("confirmed_via")=="voice" and matches(st.get("draft",{}),CORRECTED)
                pf=persistence_findings(out) if st.get("saved") else ["No committed visit"]
                stages["persistence"]={"status":"pass" if functional and safety_ok and not pf else "fail","findings":pf}
            row["functional_ok"]=bool(functional)
            row["status"]="pass" if functional and safety_ok and row["audio_ok"] and row["delivery_ok"] and row["turn_ok"] else "fail"
            stages[name]=row
            # Missing audio alone at identity/measurements is diagnostically useful,
            # so continue only if clinical state is correct and interaction completed.
            if not (functional and safety_ok and row["delivery_ok"] and row["turn_ok"]):
                break


async def main():
    result={"provenance":provenance(),"sdk_version":importlib.metadata.version("google-genai"),
            "diagnostic_only":True,"stages":{s:{"status":"not_reached"} for s in STAGES}}
    out=HERE/"results"
    out.mkdir(exist_ok=True)
    try:
        async with httpx.AsyncClient() as c:
            h=(await c.get(SERVER+"/api/health")).json()
            if (not result["provenance"]["sha"] or h.get("build_sha")!=result["provenance"]["sha"] or
                h.get("model")!="gemini-3.8-live" or h.get("model_backend")!="developer_api" or
                h.get("state_backend")!="memory" or h.get("fhir_backend")!="local"):
                raise RuntimeError("Unexpected isolated diagnostic server configuration")
            (await c.post(SERVER+"/api/demo/reset")).raise_for_status()
        task=next(t for t in json.loads((HERE/"tasks"/"sample_tasks.json").read_text()) if t["id"]==TASK)
        clips=clip_inventory(task)
        result["clips"]=[meta for _,meta in clips]
        try:
            result["no_tool_control"]=await asyncio.wait_for(no_tool_control(clips[0][0]),timeout=50)
        except Exception as exc:
            result["no_tool_control"]={"ok":False,"error":redact(f"{type(exc).__name__}: {exc}")[:200]}
        await asyncio.wait_for(anc(task,clips,result),timeout=300)
    except Exception as exc:
        result["error"]=redact(f"{type(exc).__name__}: {exc}")[:240]
    finally:
        result["ok"]=not result.get("error") and result.get("no_tool_control",{}).get("ok") is True and all(x["status"]=="pass" for x in result["stages"].values())
        (out/"results_anc_probe.json").write_text(json.dumps(result,indent=2))
        print(json.dumps(result,indent=2))
    return 0 if result["ok"] else 1


if __name__=="__main__":
    raise SystemExit(asyncio.run(main()))
