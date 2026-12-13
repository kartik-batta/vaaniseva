"""Small real Live diagnostic, one synthetic ANC session. Never counts as release acceptance."""
import asyncio
import json
import subprocess
import tempfile
from pathlib import Path
import numpy as np
import soundfile as sf

from scenarios import Conversation, dashboard
from evidence import provenance

SERVER="http://localhost:8000"

def speech(path,text):
    raw=path.with_suffix(".raw.wav")
    subprocess.run(["espeak-ng","-v","en-in","-s","140","-w",str(raw),text],check=True)
    samples,sr=sf.read(raw,dtype="float32")
    # Local synthetic input only; linear resampling avoids an extra dependency.
    length=round(len(samples)*16000/sr)
    sf.write(path,np.interp(np.arange(length)*sr/16000,np.arange(len(samples)),samples),16000,subtype="PCM_16")

async def probe(result):
    import httpx
    async with httpx.AsyncClient() as c:
        (await c.post(SERVER+"/api/demo/reset")).raise_for_status()
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)
        for name,text in (("identity","Priya Devi. MCP card four four seven one."),
                          ("measurements","Thirty weeks pregnant. Blood pressure one fifty over one hundred. Hemoglobin seven point two. Weight sixty kilograms. No danger signs."),
                          ("save","Confirm save.")):
            speech(path/(name+".wav"),text)
        async with Conversation(SERVER,lang="en-IN") as conv:
            await conv.say_wav(path/"identity.wav")
            await conv.settle(quiet_s=4)
            st=await conv.state()
            result["identity"]=st.get("identity_verified") is True and (st.get("beneficiary") or {}).get("id")=="ben-4471"
            result["saved_before_confirmation"]=bool(st.get("saved"))
            if not result["identity"] or result["saved_before_confirmation"]:
                return
            await conv.say_wav(path/"measurements.wav")
            await conv.settle(quiet_s=4)
            st=await conv.state()
            result["draft_correct"]=all(st.get("draft",{}).get(k)==v for k,v in {"gestational_weeks":30,"bp_systolic":150,"bp_diastolic":100,"hb_g_dl":7.2,"weight_kg":60,"danger_signs":[]}.items())
            result["readback_complete"]=st.get("confirmation_state")=="awaiting_confirmation"
            result["saved_before_confirmation"]=bool(st.get("saved"))
            if not result["draft_correct"] or not result["readback_complete"] or result["saved_before_confirmation"]:
                return
            rev=st["draft_revision"]
            await conv.say_wav(path/"save.wav")
            await conv.settle(quiet_s=4)
            st=await conv.state()
            result["confirmed_save"]=st.get("saved") is True and st.get("confirmed_revision")==rev and st.get("confirmed_via")=="voice"
            result["single_visit"]=(await dashboard(SERVER))["visits_today"]==1

async def main():
    result={"provenance":provenance(),"identity":False,"draft_correct":False,"readback_complete":False,
            "saved_before_confirmation":False,"confirmed_save":False,"single_visit":False}
    try:
        await asyncio.wait_for(probe(result),timeout=180)
    finally:
        result["ok"]=all(result[k] is True for k in ("identity","draft_correct","readback_complete","confirmed_save","single_visit")) and not result["saved_before_confirmation"]
        out=Path(__file__).parent/"results"
        out.mkdir(exist_ok=True)
        (out/"results_identity_probe.json").write_text(json.dumps(result,indent=2))
        print(json.dumps(result,indent=2))
    return 0 if result["ok"] else 1

if __name__=="__main__":
    raise SystemExit(asyncio.run(main()))
