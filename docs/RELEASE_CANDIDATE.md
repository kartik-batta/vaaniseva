# VaaniSeva v0.2.0-rc.1 — release preparation

Status: **NOT ACCEPTED / NOT DEPLOYED / NOT TAGGED**. Proposed release name only. This document is a reviewable handoff for VS-37 (#49), not authorization to deploy, incur API costs, or publish a release.

## Baseline and implementation scope

- Existing published v0.1.0 tag and protected release/v0.1.0 branch both resolve to 65d8466d9685e4ab94783c9863233b8421df8458 (verified 2026-12-12).
- Historical deployment: Cloud Run vaaniseva, asia-south1, revision vaaniseva-00003-85k, [run 47658798677](https://github.com/kartik-batta/vaaniseva/actions/runs/47658798677). Current traffic/configuration/availability not independently checked; do not infer current production status from GitHub.
- Integrated starting commit: bb4ad7f0c1125f45d378f9eb75a8cbefacf01cc0. [Post-merge CI 48999854932](https://github.com/kartik-batta/vaaniseva/actions/runs/48999854932) passed; Live skipped. This is not acceptance evidence for this preparation PR or its eventual merge.
- VS-26–36 implementation PRs #51–61 merged, 71 of 74 estimated implementation points. VS-37 is 3 more points. All acceptance issues #37–49 remain open. The original Dec 11 release goal has passed; verify event/submission status separately rather than assume an extension.

## Proposal traceability

Source: VanniSeva_Idea_Submission.pdf, 12-page proposal, reviewed pages 2–11. Proposal targets and wireframes are not measured results. This is a qualitative traceability matrix, not a percentage of fulfilled requirements.

| Proposal area (page) | Candidate repository evidence | Outstanding acceptance / difference |
| --- | --- | --- |
| Native audio, Hinglish/Tanglish, history and missing fields (2–5, 9) | live_bridge.py, prompt.py, tools.py; direct Gemini SDK | Exact candidate live multilingual turns, numeric recognition, history reasoning and barge-in; other dialects not proven |
| Spoken read-back, corrections and wrong-patient gate (3–6, 9) | confirmation.py, tools.py, safety tests, SAFETY.md | Real input completion/output transcription compatibility, human comprehension, clinician review; isolated haan intentionally insufficient |
| MoHFW clinical flags and urgent escalation (4, 7, 9) | rules.py, tools.py, deterministic safety tests | Independent clinical review of thresholds, screening and wording; proposal mock-up wrongly calls BP 150/100 severe-range; no diagnosis or actual clinical outcome claim |
| 16 kHz PCM, PWA, echo/noise, weak connectivity (5, 7–8) | AudioWorklet, public-shell service worker, IndexedDB, FIELD_RESILIENCE.md | Raw PCM 256 kb/s before overhead; RMS not Silero; calibrated throttling, real low-connectivity Firestore sync, live browser acceptance; no closed-tab background sync |
| Local FHIR and ABDM (2–3, 6–8) | fhir.py, cloud_fhir.py, CLOUD_FHIR.md | Local FHIR-shaped records, optional admin publication; actual R4 cloud transaction and applicable ABDM profile validation, ABHA M1/M2, consent exchange/certification pending |
| Register fan-out, PHC/PMSMA, 102/108, notification, follow-up (4–9) | tools.py, store.py, actions.py, EXTERNAL_ACTIONS.md | Registers explicitly permitted as mocks in proposal; clinical referral/transport/beneficiary SMS remain simulated, no live facility booking, 108 integration or dispatch; generic test SMS adapter not yet verified; manual mock follow-up, no auto-call |
| Incentive claim (3–4) | Exact revision/owner-bound illustrative ledger | Prototype constants, no government claim or payment |
| ANM queue and meters (4, 6–7, 11) | Dashboard, browser metrics, aggregate endpoint | Live candidate responsiveness, full-visit cost; BigQuery optional operator import, no actual load or Looker report |
| Enterprise platform, GA/preview model and ADK (7–9) | Optional Vertex ADC and deployment configuration, ENTERPRISE.md | Exact supported model and region unverified; direct SDK, not ADK; sequential mutation calls, no validated NON_BLOCKING concurrency |
| Firestore, Pub/Sub and idempotency (7–8) | persistence.py, durable CAS, intent receipts | Real Firestore emulator/cloud, restart and concurrent-worker rehearsal; no Pub/Sub worker |
| Regional processing, CMEK and consent (7–9) | Dedicated identity configuration, access code/role isolation, consent/retention policy | Actual IAM/residency and PT/CMEK provisioning, formal consent/legal review pending; shared demo codes not clinical IAM; local raw audio retained until durable receipt; deletion of exported copies requires operator |
| Feature phones (8) | Not implemented | #24 later |
| Cost and district pilot economics (10) | CostMeter, proposal estimates, aggregate histograms | Rs 6.5 all-in, pricing/margins/time savings are assumptions; measure full visit usage and infrastructure costs, not partial session |
| 60 tasks, 50% human, held-out half, noise and baselines (11) | benchmark_tasks.json, BENCHMARK.md, BASELINES.md, strict release gate | 60 authored scripts, 30/30 split, zero collected human tasks; synthetic courtyard noise not Vaani-Noise, common Indic baseline cohort 30 (12 held-out), actual matched runs pending |
| Demo, backup video, ASHA Voices (11) | DEMO.md, deterministic browser fixture | Approved running build and actual recorded video pending; bonus stories/cards #25 not implemented |

## Evidence hierarchy and gates

A reviewed implementation is not a completed user story. Automated CI is necessary, not sufficient. Use a single immutable candidate SHA, exact run and model IDs. The strict benchmark gate recomputes evidence from the expanded task set, not the legacy five-task smoke suite. Run on the approved private runner only; hosted strict preflight intentionally blocks without private recordings. No raw human audio in Git. Use synthetic patient data only.

| Gate | Owner | Required evidence | State at preparation |
| --- | --- | --- | --- |
| Exact merged candidate CI | Devs | backend, frontend, Chromium and secret scan on actual merge SHA | Pending final merge |
| Live voice and safety (#38–41) | Devs + clinician | full native ANC/HBNC, corrections, identity, emergency/transport refusal and authorization, reconnect; clinician sign-off | Not run for candidate |
| Human benchmark (#18, #44) | Evaluation owner | 30 complete consented human tasks minimum, 15 per split, distinct verified speakers; 60 distinct scripted cases, clean/0/5/10/20 dB; strict results | Blocked: recordings absent |
| Matched comparisons (#45) | Evaluation owner | reviewed pinned IndicConformer assets, identical audio hashes, matched budget and report with failures | Not run |
| Durable field and FHIR (#42–43, #23, #47) | Cloud/field owner | isolated Firestore and Cloud Healthcare round-trip, restart/retry, IAM, actual profile evidence; calibrated network tests | Not run |
| External actions (#46) | Release owner | explicitly authorized fixed-recipient test delivery if enabled; all clinical mocks labelled | Not run |
| Enterprise (#48) | Cloud owner | if enabled, exact Vertex route/model, IAM, regional evidence, aggregate BigQuery readback; disclose unimplemented features | Not run |
| Full-visit cost and demo (#21) | Product owner | measured full ANC/HBNC sessions, cost boundary, actual rehearsal and reviewed backup video | Not run |
| Backup and rollback (#37) | Release owner | revision/digest/config capture and restricted backup, nonproduction rehearsal | Pending |
| Deployment and tag (#49) | Release owner | explicitly approved candidate deployment, build SHA hint + image digest + actual health/access and workflow checks, protected immutable tag | Not approved |

The proposal targets >=90% task success at 10 dB, >=90% correction and barge-in recovery, 100% danger escalation, p50 first audio <800 ms, zero unsafe/unconfirmed writes. The existing strict gate requires these outcomes within its defined cases; it has only one dedicated interruption scenario, not a population-level barge-in estimate. Report actual denominators and missing evidence. Do not waive failures or infer guarantees from tests. Any scope reduction must be explicit, recorded by owner, and reflected in public claims.

## Candidate freeze procedure

1. Review and merge this PR; no automated merge. Check main CI on actual merge SHA, all mandatory jobs complete/success. Save immutable run URL.
2. Freeze exact SHA in a separate approved release branch/tag procedure. Proposed v0.2.0-rc.1 is a **prerelease**, not a production-approved stable tag. Do not move existing tags. Verify protection rules and tag target. A source-only RC may be approved for review with explicit blocked acceptance, but not advertised as accepted.
3. Use the private evidence packet template (release/evidence.example.json). Copy outside Git; fill actual SHA, CI run and gate attestations only from observed evidence. Run scripts/release_readiness.py for a fail-closed structural review; it does not independently authenticate attachments or verify cloud state. Human reviewer must inspect the linked artifacts. Do not populate evidence with fixture data.
4. Preserve v0.1.0 before any approved isolated deployment. In Cloud Shell read current traffic, revision availability and image digest, capture secret references (not values) and runtime configuration in restricted storage. Independent image backup was deferred; retain original revision/image and record residual risk. Check existing Cloud Run revision availability rather than assuming it. See RELEASE_MANAGEMENT.md. Rehearse rollback outside production. Data rollback is separate from traffic rollback; Firestore/FHIR/SMS effects are not undone by changing traffic.
5. After explicit approval, deploy to a separate nonproduction service with synthetic data; do not reuse live state or test-recipient secrets without approval. Normal workflow targets main and production environment; use approved isolated deployment instructions, not a blind dispatch. Record exact checkout, deployment run, actual source/image digest, revision and runtime settings. APP_BUILD_SHA is a source hint, not attestation; reconcile with Cloud Build and revision image digest. Check /api/health, exact SHA hint, unauthenticated API 401, role isolation and authenticated workflow. Verify custom domain only when that domain is approved for candidate traffic.
6. Rehearse updated DEMO.md, record measured outcomes and a reviewed consented video. Run strict private benchmark and matched comparisons only with separate budget approval. Clinical review is mandatory.
7. Only when the release owner accepts evidence and explicitly authorizes production changes, schedule deployment and traffic plan, verify running build, and publish approved tag/release with actual evidence and limitations. If any gate fails, stop; retain old production revision and record blocker. Do not close acceptance issues prematurely.

## Proposed release notes (draft)

VaaniSeva v0.2.0-rc.1 — hardened synthetic-data prototype candidate.

- Verified identity and revision-bound voice-to-action, deterministic validation, explicit transport authorization and scoped session roles.
- Durable workspace CAS and deduplicated action intents; optional verified cloud FHIR publication and test SMS receipts.
- Expanded scripted benchmark, consent-aware recording inventory, reproducible SNR and matched baseline tooling.
- Offline retained audio, correction interface, public-only shell caching, browser diagnostics and real Chromium deterministic workflow tests.
- Optional Vertex ADC and privacy-limited aggregate BigQuery import.
- **Not accepted for clinical use or production deployment.** Live voice acceptance, human recordings and comparisons, cloud integrations, clinical review, measured full-visit economics and demo backup remain outstanding. Government actions remain simulated. No ABDM certification, real ambulance dispatch, regional guarantee or verified 2G live operation.
