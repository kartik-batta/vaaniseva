"""Real-browser end-to-end checks (VS-14, VS-15), run in CI against the real Gemini Live API.

Headless Chromium plays a WAV file as its microphone, so the actual voice console runs end to end:
AudioWorklet capture -> client VAD and noise gate -> WebSocket -> Gemini Live -> playback, meters, cost.

  python eval/browser_e2e.py --server http://localhost:8000 --audio-dir eval/audio_tts \\
      --noise eval/noise/synthetic_courtyard.wav

Scenarios:
  meters      a spoken visit; the sidebar must show time to first audio (last, p50/p90), tool round-trip
              and rupee cost, and the server must have logged the browser's latency metrics (JSONL)
  noise_gate  a visit spoken at 10 dB SNR followed by 20 s of noise only, with the noise gate on; the
              mother must be identified and the noise alone must not create any new ASHA turn
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import soundfile as sf

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from app.security import redact  # noqa: E402
from evidence import provenance

SR = 16000


def load(path: Path) -> np.ndarray:
    audio, sr = sf.read(path, dtype="float32")
    assert sr == SR, f"{path} must be 16 kHz"
    return audio if audio.ndim == 1 else audio.mean(axis=1)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds), dtype="float32")


def noise_at(level_rms: float, seconds: float, noise_file: Path) -> np.ndarray:
    n = load(noise_file)
    n = np.tile(n, int(np.ceil(seconds * SR / len(n))))[: int(seconds * SR)]
    return (n * level_rms / (np.sqrt(np.mean(n ** 2)) + 1e-12)).astype("float32")


def write_mic(parts: list[np.ndarray]) -> Path:
    path = Path(tempfile.mkdtemp()) / "mic.wav"
    sf.write(path, np.clip(np.concatenate(parts), -1, 1), SR, subtype="PCM_16")
    return path


def mic_for_meters(audio_dir: Path) -> Path:
    task = audio_dir / "anc-priya-hrp"
    return write_mic([silence(1.5), load(task / "0.wav"), silence(9), load(task / "1.wav"), silence(60)])


def mic_for_noise_gate(audio_dir: Path, noise_file: Path) -> tuple[Path, float]:
    """10 dB noisy turn, then noise only at the same level. Returns the file and the noise-only start time."""
    sys.path.insert(0, str(HERE))
    from mix_noise import active_rms, mix

    clean = load(audio_dir / "anc-priya-hrp" / "0.wav")
    level = active_rms(clean, SR) / (10 ** (10 / 20))
    noisy = mix(clean, load(noise_file), 10, np.random.default_rng(7))
    lead = noise_at(level, 1.5, noise_file)
    tail = noise_at(level, 60, noise_file)
    return write_mic([lead, noisy, tail]), (len(lead) + len(noisy)) / SR


async def browser(p: Any, mic: Path) -> Any:
    return await p.chromium.launch(args=[
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        f"--use-file-for-fake-audio-capture={mic}", "--autoplay-policy=no-user-gesture-required"])


async def meter(page: Any, label: str) -> str:
    return (await page.locator(".meters dl div", has_text=label).locator("dd").inner_text()).strip()


async def wait_until(fn, timeout: float, every: float = 0.5) -> bool:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        if await fn():
            return True
        await asyncio.sleep(every)
    return False


async def start_console(page: Any, server: str) -> None:
    await page.goto(server)
    await page.get_by_role("button", name="Start talking").click()
    await page.wait_for_selector(".dot.live", timeout=30000)


async def visit_name(page: Any) -> str:
    h = page.locator(".readback:not(.empty) h2")
    return (await h.inner_text()).strip() if await h.count() else ""


async def scenario_meters(p: Any, server: str, audio_dir: Path, _noise: Path) -> dict[str, Any]:
    async with httpx.AsyncClient() as c:
        before = len((await c.get(f"{server}/api/metrics")).json())
    b = await browser(p, mic_for_meters(audio_dir))
    page = await (await b.new_context(permissions=["microphone"])).new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        await start_console(page, server)
        identified = await wait_until(lambda: _is(visit_name(page), "Priya Devi"), 45)

        async def meters_filled() -> bool:
            return "ms" in await meter(page, "First audio p50") and "ms" in await meter(page, "Tool round-trip")
        filled = await wait_until(meters_filled, 60)
        await asyncio.sleep(3)
        values = {k: await meter(page, k) for k in ("First audio, last turn", "First audio p50", "Tool round-trip",
                                                     "Cost this visit")}
    finally:
        await b.close()
    async with httpx.AsyncClient() as c:
        logged = [m for m in (await c.get(f"{server}/api/metrics")).json()[before:] if m.get("ttfa_ms") is not None]
    cost = float(re.sub(r"[^\d.]", "", values["Cost this visit"]) or 0)
    ok = identified and filled and bool(logged) and cost > 0 and not errors
    return {"ok": ok, "identified": identified, "meters": values, "cost_rs": cost, "cost_shown": cost > 0,
            "metrics_logged": len(logged), "page_errors": errors[:3],
            "why": "" if ok else f"identified={identified} meters_filled={filled} logged={len(logged)} errors={errors[:1]}"}


async def _is(coro, expected: str) -> bool:
    return (await coro) == expected


async def scenario_noise_gate(p: Any, server: str, audio_dir: Path, noise: Path) -> dict[str, Any]:
    mic, noise_only_at = mic_for_noise_gate(audio_dir, noise)
    b = await browser(p, mic)
    page = await (await b.new_context(permissions=["microphone"])).new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        t0 = time.perf_counter()
        await start_console(page, server)
        gate_on = await page.locator("label.toggle input").is_checked()
        identified = await wait_until(lambda: _is(visit_name(page), "Priya Devi"), 45)
        # let the noisy turn and the agent's reply finish, then watch a noise-only window
        await asyncio.sleep(max(0.0, noise_only_at + 8 - (time.perf_counter() - t0)))
        users_before = await page.locator(".msg.say.user").count()
        await asyncio.sleep(20)
        users_after = await page.locator(".msg.say.user").count()
        texts = await page.locator(".msg.say.user").all_inner_texts()
    finally:
        await b.close()
    phantom = users_after - users_before
    ok = gate_on and identified and phantom == 0 and not errors
    return {"ok": ok, "noise_gate_on": gate_on, "identified": identified, "phantom_user_turns": phantom,
            "page_errors": errors[:3], "last_user_text": redact(texts[-1])[:120] if texts else "",
            "why": "" if ok else f"gate_on={gate_on} identified={identified} phantom_turns={phantom} errors={errors[:1]}"}


SCENARIOS = {"meters": scenario_meters, "noise_gate": scenario_noise_gate}


async def main() -> int:
    from playwright.async_api import async_playwright

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--audio-dir", default=str(HERE / "audio_tts"))
    ap.add_argument("--noise", default=str(HERE / "noise" / "synthetic_courtyard.wav"))
    ap.add_argument("--only", nargs="*", choices=list(SCENARIOS))
    a = ap.parse_args()
    results: dict[str, Any] = {}
    async with async_playwright() as p:
        for name in a.only or SCENARIOS:
            t = time.perf_counter()
            try:
                res = await asyncio.wait_for(SCENARIOS[name](p, a.server, Path(a.audio_dir), Path(a.noise)), 240)
            except Exception as exc:  # noqa: BLE001
                res = {"ok": False, "why": f"error: {type(exc).__name__}: {redact(exc)[:200]}"}
            res["seconds"] = round(time.perf_counter() - t, 1)
            results[name] = res
            print(f"[{'PASS' if res['ok'] else 'FAIL'}] browser:{name} {res.get('why', '')}")
            print(f"      metrics: {redact(json.dumps({k: v for k, v in res.items() if k not in ('ok', 'why')}, ensure_ascii=False))[:400]}")
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "results_browser.json").write_text(json.dumps({"provenance": provenance(), "browser": results}, indent=2, ensure_ascii=False))
    return 0 if all(r["ok"] for r in results.values()) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
