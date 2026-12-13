# VaaniSeva: Agile delivery plan for the prototype

**Release goal (11 Dec 2026):** a judge watches an ASHA speak a maternal visit in Hinglish over courtyard noise. She interrupts to correct one value. The agent reads the record back, saves a FHIR record, flags the high-risk pregnancy and books the referral, 102 transport and SMS. Latency and cost are visible on screen the whole time.

Team: 2 developers plus an AI coding assistant. Methodology: Scrum-lite with short sprints, a GitHub-native backlog (milestones = sprints, labels = epics, issues = stories) and a continuously refined product backlog.

## 1. Roles

| Role | Who | Owns |
| --- | --- | --- |
| Product Owner | Team lead | Backlog order, acceptance, demo story |
| Dev A: Voice and client | Developer 1 | Gemini Live bridge, audio worklets, voice console UI, latency metrics |
| Dev B: Agent and data | Developer 2 | Tools, rules engine, FHIR store, adapters, dashboard API, evaluation harness |
| Scrum facilitator | Rotates daily | Stand-up, blockers, burndown |
| AI coding assistant | Claude | Scaffolding, tests, refactors, reviews; every change goes through a human review |

## 2. Cadence (1 week)

| When | Sprint | Goal |
| --- | --- | --- |
| Fri 4 Dec (PM) | Sprint 0: setup and spikes | Repo, CI, API keys, Gemini Live access test, Hinglish-plus-noise spike |
| Sat 5 to Mon 7 Dec | Sprint 1: voice to record | Speak a visit, confirm it, save a FHIR record; rules engine flags risk |
| Tue 8 to Thu 10 Dec | Sprint 2: act, harden, measure | Referral, transport and SMS actions; ANM dashboard; noise resilience; evaluation run |
| Fri 11 Dec | Release: demo hardening | Freeze, rehearse the demo 20 times, record backup video, submit |

**Ceremonies.** Daily stand-up at 10:00 (15 min: yesterday, today, blockers). Sprint planning at the start of each sprint (45 min). Review and retro at the end of each sprint (30 min each), demoing on the real build. Backlog refinement happens continuously in GitHub issues.

**Velocity assumption.** About 26 story points per 3-day sprint for 2 developers using an AI assistant. The Sprint 1 velocity re-baselines Sprint 2.

## 3. Definition of Ready and Definition of Done

**Ready:** the story has a user, a goal and testable acceptance criteria; dependencies are known; it is estimated and fits one sprint.

**Done:**

- Code merged to `main` through a pull request reviewed by the other developer
- Unit tests written and CI green (`pytest`, frontend build)
- Acceptance criteria demonstrated on a running build
- No secrets in the repo; synthetic data only
- Safety rules respected: no unconfirmed write, no diagnosis text from the model
- README or docs updated if behaviour or setup changed

## 4. Epics

| ID | Epic | Outcome |
| --- | --- | --- |
| E1 | Real-time voice loop | Sub-second, interruptible Hinglish and Tanglish conversation |
| E2 | Visit capture and reasoning | Gemini fills ANC and newborn slots, compares with history, asks only what is missing |
| E3 | Safety and rules | Deterministic validation and danger-sign flags; confirm before write |
| E4 | Actions and FHIR | FHIR bundle saved; referral, transport, SMS, incentive actions |
| E5 | Dashboard and metrics | ANM high-risk queue; per-turn latency and rupee cost |
| E6 | Field resilience | Noise handling, reconnect, offline queue |
| E7 | Evaluation | Benchmark harness, baselines, results slide |
| E8 | Demo and delivery | Deployed build, demo script, backup video |

## 5. Product backlog (ordered)

Points use the Fibonacci scale. `S1` and `S2` mark the sprint; `R` is the release day; `Later` is out of prototype scope.

| ID | Story | Epic | Pts | Sprint | Acceptance criteria |
| --- | --- | --- | --- | --- | --- |
| VS-1 | As a developer, I need the repo, CI and environment config so that we ship safely from day one | E8 | 2 | S0 | CI runs tests and frontend build on every PR; `.env.example` documents keys |
| VS-2 | Spike: confirm Gemini Live access and Hinglish behaviour under noise | E1 | 3 | S0 | Model ID that works is recorded; phantom-speech behaviour noted; VAD settings chosen |
| VS-3 | As an ASHA, I can talk to the agent and hear it reply in my language mix | E1 | 5 | S1 | Mic streams 16 kHz PCM; agent audio plays; transcripts show for both sides |
| VS-4 | As an ASHA, I can interrupt the agent and it stops talking at once | E1 | 3 | S1 | Playback flushed within 500 ms of `interrupted`; barge-in time is logged |
| VS-5 | As an ASHA, I name the mother and the agent loads her history | E2 | 3 | S1 | `get_beneficiary_history` returns the last visit; agent mentions a relevant trend |
| VS-6 | As an ASHA, I speak the visit and the agent fills the visit form, asking only for missing fields | E2 | 5 | S1 | `update_visit` slots update live in the read-back card; required fields enforced |
| VS-7 | As a supervisor, I need every value checked against safe ranges and danger-sign rules | E3 | 5 | S1 | Rules engine covers BP, Hb, oedema, danger symptoms and newborn signs; unit tests for each rule |
| VS-8 | As an ASHA, I hear the record read back and must say "haan" before it is saved | E3 | 3 | S1 | `save_visit` refuses without explicit confirmation; test proves it |
| VS-9 | As the health system, I receive the visit as an ABDM-profile FHIR R4 bundle | E4 | 5 | S1 | Bundle has Encounter, Observations (LOINC), Conditions for flags; stored and viewable |
| VS-10 | As an ASHA, a high-risk visit books a PHC referral in the same conversation | E4 | 3 | S2 | Appointment resource created; shown on the actions panel |
| VS-11 | As a mother, I get an SMS and a follow-up call scheduled | E4 | 2 | S2 | Mock SMS outbox entry with Hindi text; follow-up task created |
| VS-12 | As an ASHA in an emergency, the agent requests 102 transport and alerts the ANM | E3 | 3 | S2 | Emergency danger signs trigger transport request and supervisor alert regardless of conversation state |
| VS-13 | As an ANM, I see a live high-risk queue and today's visits | E5 | 5 | S2 | Dashboard updates within 2 s of a save; filters by risk |
| VS-14 | As a judge, I see time to first audio, tool round-trip and rupee cost per turn | E5 | 3 | S2 | Sidebar shows p50/p90 TTFA and cost; numbers logged to JSONL |
| VS-15 | As an ASHA in a noisy courtyard, the agent ignores background noise | E6 | 3 | S2 | Browser noise suppression and client VAD gate on; tested at 10 dB SNR |
| VS-16 | As an ASHA on a weak network, a dropped call resumes without losing the visit | E6 | 3 | S2 | Session resumption handle stored; slot state survives a reconnect |
| VS-17 | As the team, we can run the spoken benchmark against baselines | E7 | 5 | S2 | Noise mixer and runner produce task success by SNR with 95% confidence intervals |
| VS-18 | As the ASHA, my incentive claim is logged automatically | E4 | 1 | S2 | Incentive ledger entry per completed ANC visit |
| VS-19 | As the team, the prototype runs on Cloud Run with a public demo URL | E8 | 2 | R | Container deploys; secrets in Secret Manager |
| VS-20 | As the team, we have a rehearsed demo and backup video | E8 | 2 | R | Script timed at 4 minutes; video recorded |
| VS-21 | Tanglish newborn (HBNC) visit flow | E2 | 3 | S2 | HBNC slots and newborn danger signs work in a Tamil–English conversation |
| VS-22 | Real ABDM sandbox and Cloud Healthcare API write | E4 | 8 | Later | Switch adapter from local store to GCP FHIR store |
| VS-23 | Feature-phone calling via telephony | E6 | 8 | Later | Exotel or Twilio bridge |
| VS-24 | "ASHA Voices" story capture (bonus) | E8 | 5 | Later | Consented story turned into shareable audio card |

**Sprint load:** Sprint 0 is 5 points, Sprint 1 is 29, Sprint 2 is 31, release day is 4. Sprint 2 is over the assumed velocity, so VS-21 and VS-18 are the first to drop if Sprint 1 runs slow.

## 6. Prototype scope (MVP)

**In:** browser voice console, Gemini Live native audio, ANC visit plus a basic newborn visit, rules engine, read-back and confirm, local FHIR store with an ABDM-shaped bundle, mock referral, 102, SMS and incentive adapters, ANM dashboard, latency and cost metrics, evaluation harness skeleton.

**Out (mocked or later):** production ABDM integration, real SMS gateway, telephony, multi-tenant auth, real patient data.

## 7. Risks and mitigations

| Risk | Likelihood | Mitigation |
| --- | --- | --- |
| Live model access or quota fails | Medium | Sprint 0 spike; model ID is an environment variable; fallback to `gemini-3.8-live` |
| Phantom speech under noise | Medium | Client VAD gate, LOW start sensitivity, pinned language |
| Duplicate or malformed tool calls | Medium | Idempotency keys, schema validation before writes |
| Scope creep in a 1-week window | High | Product Owner holds the line on MVP; "Later" column is visible to all |
| Clinical credibility of the rules | Medium | Rules cite MoHFW high-risk pregnancy and HBNC guidance; doctor reviews before demo |

## 8. Metrics tracked each sprint

- Story points done versus committed (burndown in the GitHub milestone)
- Task success on the spoken benchmark, by noise level
- p50 and p90 time to first audio
- Unsafe-write count (target 0)


## 9. Release checkpoint (2026-12-12)

The original Dec 11 target is historical; no extension or submission acceptance is assumed. VS-26–36 implementation PRs are merged (71/74 estimated implementation SP, excluding VS-25); VS-37 prepares the final 3 SP. These are not earned acceptance points. Issues #37–49 and related acceptance parents remain open. See [RELEASE_CANDIDATE.md](RELEASE_CANDIDATE.md) for evidence, blockers and proposed RC process. Rebaseline with Product Owner; no production deployment, paid evaluation or automatic issue closure.

## 10. RC.4 release evidence and backlog (2026-12-13)

PR #66 merged; RC.4 source published, deployment blocked. See [V0.2.0_RELEASE_READINESS.md](V0.2.0_RELEASE_READINESS.md) for proposed priorities mapped to existing stories and objective exit criteria. Do not close acceptance issues or count earned points from partial functional evidence. PO to approve next sprint scope and budget.
