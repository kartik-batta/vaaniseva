# VS-28 — Isolated synthetic demo sessions

The existing v0.1.0 deployment is unchanged. This is candidate code, not production IAM.

## Session and role contract
POST /api/login with a code in JSON returns a role and opaque workspace ID. The server issues a random, hashed-in-memory credential in an HttpOnly, Secure, SameSite=Strict cookie with two-hour absolute expiry. No legacy access code in URLs/headers/localStorage. Separate configured credentials select ASHA, ANM or admin; duplicate codes fail closed. No code configured means no secure login. Local-only opt-in APP_LOCAL_DEV is restricted to loopback/test client, disabled on Cloud Run; use trusted local testing only. Each browser login starts a fresh workspace; switching roles using a different valid code rotates the cookie and retains that workspace. Sign out/expiry ends it. No production identity or shared multi-user clinical tenancy is claimed.

ASHA captures and reads its own synthetic workspace, including read-only dashboard. ANM reads that workspace and acknowledges alerts, cannot capture or reset. Admin can capture, acknowledge, reset its own workspace, use simulator, inspect metrics/audit and upload/export benchmark recordings. No global reset. A different browser login does not share data even with the same code. Use role switching for the same-workspace demonstration. Seed history is copied, not shared. FHIR, offline notes, alerts, incentives, audit, and SSE use the workspace store. Resume handles are checked against the same workspace/visit; only one active voice connection per workspace. Local demo storage is ephemeral. Export consented recordings before expiry. Old unscoped browser notes are not automatically migrated or synced across identities.

## Controls and limits
Cookie-only auth on API and WebSocket; no wildcard CORS; reject cross-origin requests; role allowlist, cap sessions (32), login attempts (30/min global), HTTP requests (240/min/session), visits (64/workspace), active voice connections (8 global), voice duration (15 min or session expiry), and WebSocket message size/rate. Prevent reset/simulator/follow-up races with active operations. These are process-local safeguards, not distributed quotas or protection against all abuse. No real patient data. Workspace directories are cleaned opportunistically after expiry/logout and no active operations; no guaranteed secure erasure.

## Release-owner setup (not executed)
Current ASHA code remains APP_ACCESS_CODE. For future release provision distinct ANM and admin codes in Secret Manager, grant the runtime service account access, and set ANM_SECRET and ADMIN_SECRET to their names in the approved deployment invocation. Default deployment without these optional secrets offers only ASHA. Do not share admin code with judges. Local UI/harness runs via APP_LOCAL_DEV=true on loopback. Cloud Healthcare FHIR is explicitly refused in secured demo until scoped cloud persistence is implemented in VS-30/31. Do not deploy this candidate until exact-commit validation and approved role configuration.

## Remaining limitations
Shared role codes are not individual identities; authenticated users can still submit malicious input to their own demo. Session state is in-memory and lost on restart; no cross-instance security or durable data recovery. Login global limit can be exhausted; production requires managed IAM, distributed rate limits, audit retention and consent controls. No paid Gemini evaluation or real deployed acceptance claimed. Keep issue #40 open until release validation.

The approved deployment workflow accepts repository/environment variables ANM_SECRET and ADMIN_SECRET (secret names only). Runtime IAM must already grant access. Secure resume handles remain server-side and are bound to the workspace/visit. Browser workspace identifiers are non-secret guards against stale tabs. All uploaded audio has a bounded streaming body reader. Active requests can finish after expiry; no claims of atomic cancellation of an external write.

VS-31 follow-up: scoped cloud publication is opt-in over Firestore, never an unscoped Cloud Healthcare search API. Only admin may publish a committed visit in the current workspace; ASHA/ANM may read scoped receipts. Cloud resource IDs are opaque per-workspace/per-visit UUIDs. See CLOUD_FHIR.md for trust boundary and dedicated synthetic store IAM.


**VS-32 recording policy supersedes earlier instructions:** do not commit human recordings or export ZIPs to Git, even a private repository. Use approved private staging, assigned pseudonymous speaker slots, current consent and 30-day maximum retention. See docs/BENCHMARK.md. Hosted strict evaluation is blocked before model calls until a private recording runner is approved. Quick/full retain the five-task smoke dataset.
