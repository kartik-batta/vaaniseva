# VaaniSeva: voice for frontline care

**Live demo:** https://vaaniseva.cloud.run (ask the team for the access code) · [Demo-day runbook](docs/DEMO.md)

A real-time voice copilot for India's ASHA health workers, built on the **Gemini Live API** (native audio-to-audio).

The ASHA speaks a home visit in Hinglish, Tanglish or her own dialect. Gemini fills the visit record, reasons over the mother's past visits and asks only for what is missing. It reads the record back; she can interrupt to correct it. After she says "haan", the agent:

- saves an ABDM-shaped FHIR R4 record
- flags danger signs using deterministic rules
- books the referral, requests 102 transport and sends the mother an SMS

All of this happens in one conversation, with latency and cost on screen.

> Prototype with **synthetic data only**. Risk flags come from a rules engine, not the model. A medical officer makes every clinical decision.

## How it works

```
Browser (React PWA)                      FastAPI server                          Google
───────────────────                      ──────────────                          ──────
mic → AudioWorklet 16 kHz PCM ──ws──▶ LiveBridge ──────────────────────▶ Gemini Live (native audio)
speaker ◀─ 24 kHz PCM, flush on barge-in ◀── audio, transcripts, interrupted ◀──┘
                                         │  tool calls
                                         ▼
                                    ToolRouter ── rules.py (validate + danger signs, no LLM)
                                         │      └─ confirmation gate (needs the ASHA's own "haan")
                                         ▼
                                  FHIR store (local or Cloud Healthcare API)
                                  mock adapters: RCH/ANMOL, U-WIN, 102, SMS, incentives
                                         │
                                         ▼
                                 ANM dashboard (SSE live updates), metrics JSONL
```

**Safety gates in code, not in the prompt:**

- `save_visit` is refused unless the visit is complete **and** the ASHA's own transcribed words after the last change contain a confirmation (हाँ / haan / theek hai / aamaa / சரி) not followed by a "nahi" or "ruko".
- Any correction resets the confirmation.
- Referral, SMS and transport only run after a save. Transport also needs a high or emergency flag.
- Emergency signs alert the ANM automatically, whatever the conversation state.
- Repeated identical tool calls are de-duplicated.

## Quick start

Requirements: Python 3.11+, Node 20+, a Gemini API key, and Chrome or Edge (for the mic and AudioWorklet).

```bash
cp .env.example .env            # add GEMINI_API_KEY

# backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
APP_LOCAL_DEV=true uvicorn app.main:app --reload --port 8000

# frontend (new terminal)
cd frontend
npm install
npm run dev                     # http://localhost:5173
```

Open the voice console, tap the mic and say: *"Priya Devi ka visit hai, MCP 4471. Saatwa mahina, BP 140 by 90, Hb saat point do, weight chhappan kilo."* Then interrupt the read-back with *"ruko, BP 150 by 100 tha"*, and confirm with *"haan, save karo"*. Switch to **ANM dashboard** to see the high-risk queue, outbox and FHIR counts.

Pick **Tamil / Tanglish** in the language box for a newborn (HBNC) visit, e.g. *"Lakshmi baby visit, MCP 7730. Baby-ku ezhu naal aachu, weight 2400 grams, temperature 36.9, breastfeeding nalla irukku"*, then confirm with *"aamaa, sari"*.

**Weak signal?** In the **Voice notes** tab the ASHA records the whole visit offline. The note waits in the phone's storage (IndexedDB) and uploads when the signal returns. Gemini then extracts the same fields the live agent uses, and the draft waits for her on-screen confirmation. Rules decide the flags, the raw audio is deleted once she confirms, and referral, SMS and 102 can be triggered from the same card.

No mic or no key? `POST /api/sim/tool` runs any tool without Gemini; the tests show the full flow.

## Sprint 0: check Gemini Live with your key (VS-2)

```bash
cd backend
python scripts/live_smoke.py                       # discovers the Live-capable models your key can use and probes them
python scripts/live_smoke.py --wav my_turn.wav --noise courtyard.wav --snr 10
```

For each model it prints:

- whether the model connects, and whether it accepted the full config or the fallback one
- first-audio latency after a typed turn and after a spoken turn
- which tools it called
- what it heard
- whether 4 seconds of noise alone made it "hear" speech (a phantom turn)

Results go to `eval/results/smoke_<time>.json`. Put the first working model in `.env` as `GEMINI_LIVE_MODEL`.

## Configuration

| Variable | Default | Notes |
| --- | --- | --- |
| `GEMINI_API_KEY` | – | Gemini API key |
| `GOOGLE_GENAI_USE_VERTEXAI` | `false` | `true` to use Gemini Enterprise Agent Platform with ADC (`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`) |
| `GEMINI_API_VERSION` | `v1beta` | The Live WebSocket and preview models are served on `v1beta`; the SDK's default `v1` returns HTTP 404 |
| `GEMINI_LIVE_MODEL` | `gemini-3.8-live` | `gemini-4-live` (preview) for the lowest latency |
| `GEMINI_THINKING_LEVEL` | empty | `MINIMAL` on `gemini-4-live` |
| `FUNCTION_BEHAVIOR` | empty | `NON_BLOCKING` lets the agent keep talking while tools run |
| `VAD_START_SENSITIVITY` | `START_SENSITIVITY_LOW` | Fewer phantom turns from background noise |
| `VAD_SILENCE_MS` | `600` | End-of-turn silence |
| `TRANSCRIPTION_CUSTOM_VOCAB` | `true` | Health terms and names for input transcription |
| `FHIR_BACKEND` | `local` | `gcp` plus `FHIR_STORE_PATH` for Cloud Healthcare API |
| `OFFLINE_MODEL` | `gemini-flash-latest` | Non-live model that extracts fields from offline voice notes |
| `APP_ACCESS_CODE` | empty | ASHA login code; secured API fails closed without a configured code |
| `APP_ANM_ACCESS_CODE` / `APP_ADMIN_ACCESS_CODE` | empty | Distinct optional role codes; no privilege if absent |
| `APP_LOCAL_DEV` | false | Explicit loopback-only local test mode; disabled on Cloud Run |
| `AGENT_LANGUAGE` | `hi-IN` | Default conversation language; the console can switch to `ta-IN` or `en-IN` per visit |

If the model rejects an optional feature (custom vocabulary, compression, thinking), the bridge retries once with a minimal config.

## Tests and evaluation

**No local setup?** The *Live integration (Gemini)* GitHub Actions workflow runs the smoke test, the benchmark tasks and the behaviour scenarios against the real API. Your key stays in a GitHub environment secret, never printed or uploaded. See [docs/CI.md](docs/CI.md).

```bash
cd backend && pytest -q          # rules, tools, FHIR, API, and the Live bridge against a scripted fake Gemini session
```

The spoken benchmark lives in `eval/`, graded by the saved state, not an LLM judge.

1. Record the test set in the app's **Benchmark recorder** tab. It saves 16 kHz WAVs to `eval/audio/<task>/<turn>.wav` with the speaker ID.
2. Create noisy copies at fixed levels with `python eval/make_noisy_set.py --noise courtyard.wav --snr 20 10 5 0`.
3. Run the benchmark:

```bash
python eval/run_eval.py --mode text                 # typed turns: reasoning and tool use only
python eval/mix_noise.py clean.wav street.wav out.wav --snr 10
python eval/run_eval.py --mode audio --snr 10       # needs eval/audio/<task_id>/<turn>_snr10.wav
```

The runner reports task success with a 95% Wilson interval and p50 first-audio time. Record at least half the audio with human speakers, keep a held-out half, and never use Gemini TTS for inputs.

## Deploy (Cloud Run)

**No local setup:** follow [docs/DEPLOY.md](docs/DEPLOY.md). It covers a one-time script in Google Cloud Shell, then a **Deploy to Cloud Run** button in GitHub Actions with keyless auth, plus an access code that protects the URL. The same guide explains how to record the human-voice benchmark in the deployed app.

From a machine with `gcloud`:

```bash
gcloud auth login && gcloud config set project <your-project>
GEMINI_API_KEY=... ./deploy/cloud_run.sh               # private service
ALLOW_PUBLIC=true ./deploy/cloud_run.sh                # public demo URL (synthetic data only)
CREATE_FHIR_STORE=true ./deploy/cloud_run.sh           # also write to Cloud Healthcare API (FHIR R4)
```

The script:

- enables the APIs it needs
- stores the key in Secret Manager and lets the service read it
- optionally creates a FHIR store
- deploys from source to `asia-south1` with WebSocket-friendly settings (session affinity, 60-minute timeout, CPU always on)

It runs a single instance, because the prototype keeps dashboard state in memory. The always-on instance bills continuously, so delete the service after demo day: `gcloud run services delete vaaniseva --region asia-south1`.

## Project layout

```
backend/app/   main.py (API, WebSocket), live_bridge.py, tools.py, rules.py, fhir.py, store.py, offline.py, prompt.py, config.py
deploy/        cloud_run.sh (deploy), setup_github_deploy.sh (one-time Cloud Shell setup for the GitHub deploy)
backend/scripts/ live_smoke.py (Gemini Live spike)
backend/tests/ pytest suite (52 tests)
scripts/       secret_guard.py (find/redact secrets; used by CI)
frontend/      React + Vite PWA: voice console, voice notes (offline), read-back card, live meters, ANM dashboard, benchmark recorder; audio worklets in public/
eval/          benchmark tasks, noise mixer and generator, TTS test audio, runner, scenarios, report
docs/          AGILE_PLAN.md: sprints, backlog, definition of done
```

## Known limitations

- Rules thresholds are a prototype encoding of MoHFW HRP/HBNC guidance and need clinician review.
- RCH, U-WIN, Ni-kshay, 102 and SMS are mock adapters with realistic payloads. There is no ABDM certification yet.
- Cost per turn uses Gemini usage metadata and list prices. Check them against your billing.
- `gemini-4-live` is a preview model. Do not use it with real patient data.

### Optional durable workspace storage

`STATE_BACKEND=memory` remains the default. `STATE_BACKEND=firestore` enables versioned, synthetic-only authenticated workspace snapshots using ADC and an explicitly configured project/database/collection. Provision and validate separately before deployment. See [docs/PERSISTENCE.md](docs/PERSISTENCE.md) for failure handling, limitations, setup and rollback.

### Verified Cloud Healthcare publication

Opt-in `FHIR_BACKEND=gcp` uses a separately provisioned R4 store and durable authenticated workspace state. Local clinical save is authoritative; an admin explicitly publishes/reconciles the committed synthetic visit from the dashboard. See [docs/CLOUD_FHIR.md](docs/CLOUD_FHIR.md). No ABDM certification or real ABHA integration is claimed.

### External action receipts (VS-34)

Government register, transport, referral and beneficiary notifications remain explicitly simulated. A separate opt-in administrator-only generic connectivity SMS can be sent to one approved consenting test recipient, with durable submission intent and authenticated receipt checks. See [docs/EXTERNAL_ACTIONS.md](docs/EXTERNAL_ACTIONS.md). No production provider or payment integration is claimed.

### Field resilience (VS-35)

Public application shell caching, retained offline audio, revision-bound correction and browser timing probes. Offline capture requires an already authenticated open tab; reload requires online session verification. See [docs/FIELD_RESILIENCE.md](docs/FIELD_RESILIENCE.md). Rural 2G and actual field acceptance are not claimed.
