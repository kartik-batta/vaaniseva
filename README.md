# VaaniSeva: voice for frontline care

**Existing live prototype:** https://vaaniseva.cloud.run (ask the team for access) · [Release candidate readiness](docs/RELEASE_CANDIDATE.md) · [Demo runbook](docs/DEMO.md)

VaaniSeva is a real-time voice copilot for India's ASHA health workers, built on Gemini Live native audio-to-audio. Synthetic-data prototype only; no clinical deployment, diagnosis, treatment or production ABDM certification.

The worker identifies a synthetic beneficiary by name and MCP card, reports the visit in Hinglish or Tanglish, reviews the extracted measurements, interrupts to correct values and explicitly authorizes the complete read-back before saving. Deterministic rules produce risk flags; medical officers make clinical decisions. The candidate saves local FHIR R4-shaped records, optionally persists them in Firestore and supports separate administrator-approved Cloud Healthcare publication. Referrals, government registers, 102, beneficiary SMS, follow-up and incentives remain simulated. A separate opt-in generic connectivity SMS test can target only an approved consenting test recipient.

## How it works

    Browser PWA / AudioWorklet -> FastAPI WebSocket -> Gemini Live (native audio)
                                 -> serialized ToolRouter -> deterministic rules
                                 -> verified identity + revision-bound read-back
                                 -> local FHIR + optional Firestore CAS
                                 -> mock actions / ANM dashboard
                                 -> optional administrator Cloud FHIR publication
                                 -> optional aggregate analytics export

**Safety gates in code:**

- Verify name and MCP in a completed input transcript; no patient-specific writes before verification.
- Complete draft, exact observed read-back and explicit save phrase (e.g. "haan save karo", "aamaa save pannunga" or "confirm save") required. Isolated agreement is not sufficient. A correction or interruption invalidates authorization.
- Emergency internal alerts may precede a save; urgent care must not wait. Transport needs separate explicit authorization and high/emergency flags; no real dispatch.
- Referral proposals and mock beneficiary notifications require committed visits and appropriate risk/preconditions.
- Offline review requires separate explicit confirmation of the displayed revision. Audio stays on the device until a durable save receipt or explicit deletion. An authenticated open tab can capture offline; reload requires online session verification.
- Repeated actions are deduplicated within the supported workflow; cloud/restart acceptance remains pending.

Candidate features are not necessarily deployed at the existing URL. The release candidate is **not yet accepted**. Historical model results do not validate newer commits.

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

Open the voice console, tap the mic and say: *"Priya Devi ka visit hai, MCP 4471. Saatwa mahina, BP 140 by 90, Hb saat point do, weight sixty kilo, koi danger sign nahi."* Then interrupt the read-back with *"ruko, BP 150 by 100 tha"*, and confirm with *"haan, save karo"*. Switch to **ANM dashboard** to see the high-risk queue, outbox and FHIR counts.

Pick **Tamil / Tanglish** in the language box for a newborn (HBNC) visit, e.g. *"Lakshmi baby visit, MCP 7730. Baby-ku ezhu naal aachu, weight 2400 grams, temperature 36.9, breastfeeding nalla irukku, vera danger signs illai"*, then confirm with *"aamaa save pannunga"*.

**Weak signal?** Open Voice notes while authenticated, capture and retain the recording on the device, then synchronize when connectivity returns. Correct extracted values online and confirm the current revision. See [field resilience](docs/FIELD_RESILIENCE.md). Raw PCM is not a proven continuous 2G solution. Local test tools cannot fabricate completed read-back evidence; use deterministic tests for simulation.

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
