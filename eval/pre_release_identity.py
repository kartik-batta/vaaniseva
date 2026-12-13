"""Real Chromium and real Live connection; explicit reviewed identity is NOT native voice acceptance."""
import asyncio
import json
import os
from pathlib import Path
import tempfile

import httpx
from playwright.async_api import async_playwright, expect
from browser_e2e import browser, write_mic, silence, start_console
from evidence import provenance

SERVER = "http://localhost:8000"

async def check():
    async with httpx.AsyncClient() as c:
        health=(await c.get(SERVER+"/api/health")).json()
        assert health["build_sha"] == os.environ["GITHUB_SHA"]
        assert health["model"]=="gemini-3.8-live" and health["model_backend"]=="developer_api"
        assert health["state_backend"]=="memory" and health["fhir_backend"]=="local"
        (await c.post(SERVER+"/api/demo/reset")).raise_for_status()
    mic=write_mic([silence(120)])
    try:
        async with async_playwright() as p:
            b=await browser(p,mic)
            try:
                page=await (await b.new_context(permissions=["microphone"])).new_page()
                errors=[]
                page.on("pageerror",lambda err:errors.append(str(err)))
                await start_console(page,SERVER)
                field=page.get_by_label("Name and MCP number",exact=True)
                submit=page.get_by_role("button",name="I checked both identifiers — verify identity")
                for value in ("Priya Devi","Priya Devi MCP 5102"):
                    await field.fill(value)
                    await submit.click()
                    await expect(page.get_by_role("alert")).to_contain_text("Name and MCP",timeout=15000)
                    await expect(submit).to_be_enabled()
                    assert await page.locator(".readback:not(.empty)").count()==0
                await field.fill("Priya Devi MCP 4471")
                await submit.click()
                await expect(page.locator(".readback h2")).to_have_text("Priya Devi",timeout=15000)
                await expect(page.get_by_text("Identity verified on screen. Continue with visit measurements.",exact=True).first).to_be_visible()
                await expect(field).to_have_count(0)
                # The fallback is a user review, not model authorization and never a save.
                async with httpx.AsyncClient() as c:
                    dash=(await c.get(SERVER+"/api/dashboard")).json()
                    assert dash["visits_today"]==0
                assert not errors,errors
            finally:
                await b.close()
    finally:
        mic.unlink(missing_ok=True)
        mic.parent.rmdir()

if __name__=="__main__":
    asyncio.run(check())
    out=Path(__file__).parent/"results"
    out.mkdir(exist_ok=True)
    (out/"results_identity_review.json").write_text(json.dumps({"provenance":provenance(),"ok":True,
        "wrong_card_refused":True,"partial_refused":True,"explicit_identity_review":True,"visits_saved":0,
        "native_voice_identity_claim":False},indent=2))
    print("PASS: real browser and Live session, incomplete/conflicting identity refused, explicit review succeeds, no save")
