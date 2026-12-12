"""Browser-level synthetic offline workflow test; no Gemini or provider calls."""
import asyncio
import io
import math
import os
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
import httpx
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
SERVER = "http://127.0.0.1:8765"


async def ready():
    async with httpx.AsyncClient() as c:
        for _ in range(100):
            try:
                if (await c.get(SERVER+"/api/health")).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(.1)
    raise RuntimeError("fixture server unavailable")


async def check():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        mic = root/"mic.wav"
        with wave.open(str(mic),"wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(b"".join(struct.pack("<h", int(3000*math.sin(i*.12))) for i in range(16000*30)))
        env = {**os.environ,"DATA_DIR":str(root/"data")}
        with open(root/"server.log","w+") as log:
            proc = subprocess.Popen([sys.executable,str(ROOT/"eval/browser_offline_fixture.py")],cwd=ROOT,env=env,stdout=log,stderr=log)
            try:
                await ready()
                async with async_playwright() as p:
                    browser = await p.chromium.launch(args=["--use-fake-ui-for-media-stream","--use-fake-device-for-media-stream",
                                    f"--use-file-for-fake-audio-capture={mic}","--autoplay-policy=no-user-gesture-required"])
                    context = await browser.new_context(permissions=["microphone"])
                    page = await context.new_page()
                    errors=[]
                    page.on("pageerror",lambda e:errors.append(str(e)))
                    await page.goto(SERVER)
                    await page.get_by_role("button",name="Voice notes",exact=True).click()
                    await page.evaluate("navigator.serviceWorker.ready")
                    await page.wait_for_function("navigator.serviceWorker.controller !== null")
                    # Cache must contain public assets only.
                    cached=await page.evaluate("async()=>{const ks=await caches.keys();const rows=await Promise.all(ks.map(async k=>(await (await caches.open(k)).keys()).map(r=>new URL(r.url).pathname)));return rows.flat()}")
                    assert "/index.html" in cached and "/capture-worklet.js" in cached
                    assert not any(x.startswith("/api/") or x.startswith("/ws/") for x in cached)
                    for name,field,value,count in [("Priya Devi","Weight (kg)","60",1),("Lakshmi","Baby weight (g)","2400",2)]:
                        await context.set_offline(True)
                        await page.get_by_role("button",name="Record voice note").click()
                        await expect(page.get_by_role("button",name="Stop and keep note")).to_be_enabled()
                        await page.wait_for_timeout(1500)
                        await page.get_by_role("button",name="Stop and keep note").click()
                        await expect(page.get_by_text(f"{count} local recording(s) retained",exact=True)).to_be_visible(timeout=15000)
                        await context.set_offline(False)
                        # Intentionally use the actual online event and fallback sync control.
                        await expect(page.get_by_role("button",name="Correct extracted values")).to_be_visible(timeout=30000)
                        async with httpx.AsyncClient() as c:
                            notes=(await c.get(SERVER+"/api/offline/notes")).json()
                            note=next(n for n in notes if n["status"]=="needs_review")
                            old=note["visit"]["draft_revision"]
                            assert (await c.get(SERVER+"/api/dashboard")).json()["visits_today"]==count-1
                        await page.get_by_role("button",name="Correct extracted values").click()
                        await page.get_by_label(field,exact=True).fill(value)
                        await page.get_by_role("button",name="Apply corrections").click()
                        await expect(page.get_by_text("Corrections applied. Review the new revision before confirming.")).to_be_visible()
                        async with httpx.AsyncClient() as c:
                            stale=(await c.post(SERVER+f"/api/offline/notes/{note['id']}/confirm",params={"revision":old})).json()
                            assert not stale["result"]["ok"]
                        await page.get_by_role("button",name="I verified the name, MCP and every value: save").click()
                        await expect(page.get_by_text("Saved. Check follow-up actions below if needed.")).to_be_visible()
                        async with httpx.AsyncClient() as c:
                            notes=(await c.get(SERVER+"/api/offline/notes")).json()
                            saved=next(n for n in notes if n["id"]==note["id"])
                            assert saved["status"]=="saved" and saved["visit"]["draft_revision"]!=old
                            key="weight_kg" if count==1 else "newborn_weight_g"
                            assert saved["visit"]["draft"][key]==int(value)
                            again=(await c.post(SERVER+f"/api/offline/notes/{note['id']}/confirm",params={"revision":saved["visit"]["draft_revision"]})).json()
                            assert again["result"]["ok"]
                            dash=(await c.get(SERVER+"/api/dashboard")).json()
                            assert dash["visits_today"]==count
                            assert len((await c.get(SERVER+"/api/incentives")).json())==count
                        await expect(page.get_by_text(f"{count} local recording(s) retained",exact=True)).to_be_visible()
                    await page.get_by_role("button",name="ANM dashboard").click()
                    await expect(page.get_by_text("visits saved",exact=True)).to_be_visible()
                    await expect(page.locator(".kpi").filter(has_text="visits saved").locator("b")).to_have_text("2")
                    await context.set_offline(True)
                    await page.reload()
                    await expect(page.get_by_text("Offline shell available.",exact=False)).to_be_visible(timeout=15000)
                    assert not errors,errors
                    await browser.close()
                    print("PASS: Chromium offline capture, ANC/HBNC edit, stale confirmation, idempotent save, dashboard, shell and cache isolation")
            except BaseException:
                log.seek(0); print(log.read()[-6000:])
                raise
            finally:
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()


if __name__=="__main__":
    asyncio.run(check())
