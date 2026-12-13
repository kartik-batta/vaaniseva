# Release management and Agile hardening plan

Status: proposed for human review. Companion to [AGILE_PLAN.md](AGILE_PLAN.md), not a replacement. Product Owner approves sprint scope and releases. No application changes, paid evaluations or production deployments are authorized by this document.

## 1. Preserve the deployed baseline first (VS-25, #37)

| Item | Verified value / action |
|---|---|
| Proposed release | v0.1.0 — live synthetic-data prototype |
| Release branch | release/v0.1.0 |
| Exact deployed source | 65d8466d9685e4ab94783c9863233b8421df8458 |
| Successful deployment | [47658798677](https://github.com/kartik-batta/vaaniseva/actions/runs/47658798677) |
| Cloud Run | vaaniseva, asia-south1 |
| Revision | vaaniseva-00003-85k |
| Latest audited main before planning | 665f8187c89f161a9b78864a182df3d3a68cf1c0 |
| GitHub release/tag | Published v0.1.0; tag verified at deployed SHA on 2026-12-12 |
| Image digest/configuration | Record from actual Cloud Run revision; not yet captured |
| Data backup | Pending; current app has in-memory state and ephemeral files |

The release branch was created and verified at the deployed SHA. Do not move its head for new features. Publish the GitHub release using tag v0.1.0 targeting release/v0.1.0, not latest main. Verify the tag resolves to the exact SHA above. Protect release/* and v* tags where repository settings permit; require reviewed PRs and prevent force push/deletion. The published tag and protected main/release branch were verified on 2026-12-12. Tag immutability rules, full configuration backup and rollback rehearsal remain unverified. Independent image backup was deferred by the release owner.

### Release notes (ready for release owner to publish)

Title: VaaniSeva v0.1.0 — Live prototype baseline

- Native Gemini Live audio-to-audio in Hinglish and Tanglish, history-based capture, deterministic risk flags, spoken confirmation and FHIR-shaped records.
- ANM dashboard, interruption/correction, reconnect, offline voice notes, latency/cost meters, benchmark recorder and shared demo access code.
- Cloud Run deployed in Mumbai using keyless GitHub authentication and Secret Manager.
- FHIR backend is local in this deployment. Government register, referral scheduling, 102 transport, SMS and incentives are simulated/local prototype actions; no real patient data or clinical deployment.
- Known gaps: revision-bound confirmation, identity and action authorization, durable state, formal FHIR/ABDM conformance, human benchmark evidence and strict release gates.
- Latest full live run before this baseline: [47654789965](https://github.com/kartik-batta/vaaniseva/actions/runs/47654789965), commit 9cbe0a1e, not the deployed SHA. Five typed tasks passed, four of five clean spoken tasks passed, five of five 10 dB tasks passed, six behavioral and two browser checks passed; no human audio was evaluated. No claim of clinical validation.
- Rollback reference: revision vaaniseva-00003-85k, subject to verifying its availability and configuration.

## 2. Backup and rollback runbook

Before changing the live environment, release owner records the project ID, revision, image digest, service account, environment configuration (secret references/version numbers only), traffic split, region, deployment run, tag, and current data limitations. Store configuration snapshots in restricted storage, not in Git or public release attachments. Never export secret values. Retain the known-good revision and its image, and archive the source tag and release notes. Preserve consented benchmark recordings separately in access-controlled storage with retention/deletion policy.

Suggested read-only Cloud Shell checks (use the correct project):

```bash
gcloud run services describe vaaniseva --region=asia-south1 --format='yaml(status.traffic,status.latestReadyRevisionName)'
gcloud run revisions describe vaaniseva-00003-85k --region=asia-south1 --format='value(status.imageDigest)'
```

Verify revision availability and health before rollback. With explicit release-owner approval, Cloud Run traffic can be returned to the known-good revision:

```bash
gcloud run services update-traffic vaaniseva --region=asia-south1 --to-revisions=vaaniseva-00003-85k=100
```

This changes production traffic; do not run as part of planning or a routine PR. Verify health, unauthenticated API rejection, authenticated synthetic visit flow and dashboard after approved rollback. Record the incident and actual revision. Do not reset main or force-push; revert through reviewed PRs if needed. If the revision is missing, rebuild from the tagged commit with approved configuration using a reviewed rollback procedure; the current deploy workflow only permits main, so historical redeploy automation requires a separate reviewed change. Traffic rollback does not restore in-memory data, external actions, or database migrations. Plan and test durable backups before introducing persistent data; do not assume rollback reverses writes. Never test rollback against the live service without approval.

## 3. Branch and release discipline

- main: integrated development; all changes via reviewed PR. No direct commits, force pushes, automatic production deployment or unapproved paid evaluation.
- feat/vs-XX-short-description, fix/vs-XX-short-description, ci/vs-XX-short-description, docs/vs-XX-short-description: one bounded user story or coherent slice, consistent with existing feat/fix/ci/docs conventions.
- release/v0.1.0: preserved deployed baseline. If an urgent maintenance fix is needed, branch hotfix/vs-XX-description from the release branch, review against that branch, verify and publish a new patch tag (e.g. v0.1.1) after explicit deployment approval; backport the fix to main via PR. Never move an existing release tag.
- Next candidate: propose v0.2.0-rc.1 after review and exact-commit CI. It is not stable or production-approved. See RELEASE_CANDIDATE.md for the separate evidence gates. Do not create a release branch/tag or deploy from this preparation PR.
- Keep production traffic on the current revision until an approved candidate has passed release criteria. A main merge is not a release.

## 4. Backlog refinement (existing Scrum-lite)

Reuse the eight existing epics, labels and Fibonacci estimates. Each story has a user, testable acceptance, dependencies, estimate and reviewed PR. Existing issues retain their historical status. VS-17 (#18) remains the benchmark parent; VS-22 (#23) remains the ABDM/Healthcare integration parent; VS-20 (#21) remains demo/video. Do not close these until their complete acceptance criteria are demonstrated. VS-23 (#24) telephony and VS-24 (#25) ASHA Voices remain Later. Do not silently drop the submission's remaining production commitments: ABHA/M1/M2 and full government integration require authorized sandbox/access; telephony, CMEK, provisioned throughput, Looker Studio and ASHA Voices can be refined as later stories, not claimed complete.

| Story | Issue | Epic | Points | Planning allocation / dependencies |
|---|---|---|---:|---|
| VS-25 release baseline | #37 | E8 | 2 | Release milestone; prerequisite for implementation |
| VS-26 verified identity/confirmation/numerics | #38 | E3 | 8 | Sprint 2; safety first |
| VS-27 rules and action authorization | #39 | E3 | 5 | Sprint 2; coordinate contracts with VS-26 |
| VS-28 demo/session security | #40 | E8 | 5 | Sprint 2; independent of clinical changes |
| VS-29 strict release gates | #41 | E7 | 3 | Sprint 2; VS-17 parent |
| VS-30 persistent state/idempotency | #42 | E4 | 8 | Proposed follow-on; confirmation contracts first |
| VS-31 verified cloud FHIR | #43 | E4 | 5 | Proposed follow-on; #23 parent, cloud access |
| VS-32 human dataset/protocol | #44 | E7 | 8 | Proposed follow-on; recordings can begin now |
| VS-33 matched baselines | #45 | E7 | 5 | Proposed follow-on; VS-32 protocol |
| VS-34 verified actions/follow-up | #46 | E4 | 8 | Proposed later; VS-27, VS-30, VS-31 |
| VS-35 browser/offline/network | #47 | E6 | 8 | Proposed later; stable confirmation contract |
| VS-36 enterprise/observability | #48 | E5 | 8 | Proposed later; VS-30/31; architecture review |
| VS-37 next release validation | #49 | E8 | 3 | Release milestone; all committed acceptance evidence |

Sprint 2 open proposed load: 21 new points + 5 points already open on VS-17 = 26 points. This is a remaining-work estimate, not a claim that the original sprint commitment was 26 or that completed work costs no time. Rebaseline against actual two-developer velocity at sprint planning. Suggested next sprint: 26 points (VS-30–33); following sprint: 24 points (VS-34–36). These follow-on allocations are proposals only, unassigned in GitHub until the Product Owner approves milestones and capacity. The 11 Dec demo goal remains the original target; do not force all backlog into it. Split any oversized story, record blockers and tradeoffs, and keep unfinished scope explicit. Release milestone currently adds five new estimated points plus existing VS-20's two points; prioritize release preservation and actual rehearsal.

## 5. Execution and acceptance

For each issue: refine story and dependencies at planning; branch from current main after checking latest commit; implement smallest testable slice; add deterministic regressions; run pytest, frontend build and secret scan; update docs; open a linked PR with summary, test results, known limitations and rollback notes; request other developer review. Use 'Closes #N' only when full acceptance is met, otherwise 'Refs #N'. Never close a parent based on a partial slice. Human approves merge. Record exact commit CI evidence and demonstrate on running synthetic-data build.

Maintain daily 10:00 stand-up, planning, review/retro and issue-based burndown as in AGILE_PLAN.md. Dev A owns voice/browser/recordings; Dev B owns safety/data/FHIR; PO approves priorities and release. Actual assignments remain for the team. Do not mark a story done solely because CI is green; skipped/optional paid live checks are not acceptance evidence.

Release gates: deterministic tests/build/secret scan green, strict live checks on exact candidate SHA with approved budget, >=90% task success at 10 dB on defined 60-task protocol, >=90% correction/barge-in, 100% escalation on defined emergency cases, zero observed unsafe/wrong-patient writes, p50 <800 ms with explicit measurement boundary, human speech and held-out split reported, baseline protocol matched, real cloud FHIR round-trip, clearly marked simulated external actions, security checks, clinician review of clinical rules and demo wording, approved deployment and rollback plan, actual backup demo video. If targets cannot be met, record the failure and narrow claims; no fabricated results or silent waivers.

## 6. Definition of release done

Release owner verifies branch/tag SHA, deployment run, immutable image digest, deployed revision and exact-commit test results; verifies access control and health; documents known gaps and data recovery boundaries; publishes release notes and source snapshot, and preserves prior rollback target. No real patient data. No deployment or production traffic changes without explicit approval.

## Release-driven deployment automation

See [RELEASE_AUTOMATION.md](RELEASE_AUTOMATION.md). Once configured, published prerelease tags deploy to the candidate service after exact-commit CI; stable release jobs require explicit exact-SHA approval. The historical main-only workflow has been replaced. No release publication, IAM setup or cloud rollout occurs from merging this PR.

## RC.4 / v0.2.0 checkpoint (2026-12-13)

See [V0.2.0_RELEASE_READINESS.md](V0.2.0_RELEASE_READINESS.md) for the published source candidate, failed deployment gate, measured functional results, deferred backlog and stable qualification requirements. Existing gates and rollback policy remain unchanged.

## Current operational baseline (2026-12-13)

The baseline in section 1 is historical. Use [DEPLOYMENT_BASELINE.md](DEPLOYMENT_BASELINE.md) for the currently observed serving revisions, partial configuration backup procedure and environment-specific rollback runbook. Do not use the historical revision as an assumed current rollback target. No rollback, backup completion or release acceptance is claimed.
