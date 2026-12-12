# VS-36 — Enterprise configuration and observability

Status: opt-in implementation candidate, synthetic prototype only. No live enterprise inference, cloud load job, IAM change, provisioning or deployment performed. Keep #48 open pending acceptance.

## Actual versus proposed architecture

The production path remains Cloud Run -> browser/WebSocket -> google-genai Live bridge -> serialized ToolRouter -> local or Firestore workspace CAS -> optional Healthcare API publication. The offline extraction path uses the same configured client backend. External test SMS is separately authorized; government registers, facility availability, 102 and follow-up remain simulated. Current deployment baseline has not been migrated by this PR.

| Requirement | Actual candidate | Acceptance |
|---|---|---|
| Gemini Developer API | Default, API key from Secret Manager | Existing path retained |
| Vertex / Gemini platform | Explicit project/location/version, ADC, no API key fallback | Verify exact model and both Live/offline connections on approved synthetic build |
| Regional processing | Configurable refusal of global endpoint | Regional support and processing guarantees not verified |
| ADK | Direct SDK bridge, not ADK run_live | Separate controlled migration needed |
| Nonblocking tools | Optional SDK behavior flag; router executes sequentially | No asynchronous cancellation safety claim |
| BigQuery | Admin aggregate export and explicit operator load | Actual dataset/schema/receipt not verified |
| Looker Studio | Optional private report from aggregate table | Not provisioned |
| Firestore and FHIR | Existing optional durable paths | Actual cloud round-trip remains pending |
| CMEK, provisioned throughput | Not provisioned | Separate service/model-specific design and verification |

## Vertex ADC setup (approved release owner only)

Use a dedicated runtime identity, not the deployer or default compute service account. Enable Vertex API separately in the approved project. Grant only the permissions required by the selected model; roles/aiplatform.user at the approved project is the predefined starting point, not a claim of a minimal custom role. Scope Firestore and Healthcare permissions separately; access-code Secret Manager accessor bindings only on their individual secrets. Do not grant project owner/editor or use a downloaded service-account key. The GitHub deployer remains WIF-authenticated, with serviceAccountUser on the chosen runtime identity. Existing deployer grants should be reviewed separately.

For Cloud Run, set MODEL_BACKEND=vertex, VERTEX_LOCATION=the explicitly approved supported endpoint, VERTEX_API_VERSION=v1beta1 (or verified v1), REQUIRE_REGIONAL_ENDPOINT=true, RUNTIME_SA=dedicated identity, DEPLOY_ONLY=true. GitHub deployment consumes the matching repo/environment vars (GCP_RUNTIME_SA for identity). The deploy script does not provision Vertex in this mode; it refuses missing identity/location and omits the Gemini API key secret. Access/ANM/admin secret bindings must already exist. Keep the developer path default until owner approves the change. The SDK obtains ADC with explicit project/location; no API-key or global fallback. No claim that the configured model IDs are available in this region; a failed connect is not automatically routed elsewhere. Existing safe Live config retry stays on the same backend/model/location.

The Cloud Run region is not an inference guarantee. Google documentation distinguishes endpoint, at-rest residency and ML processing, including global endpoint and preview exclusions, and regional processing outside US/EU may require single-zone Provisioned Throughput for supported capabilities. Verify selected live and offline model availability, launch stage, applicable terms and capability/location matrix; record actual project, endpoint, exact revision, approved throughput configuration and synthetic smoke outcomes in a restricted release record. Do not infer regional guarantee from endpoint success or network geolocation. Public /api/health exposes the selected backend, never marks inference location verified. If a required regional guarantee cannot be established, do not send real patient data or silently route globally. All current data must be synthetic regardless. CMEK requires separate supported key location, service agent grants and resource provisioning; default provider encryption is not a CMEK claim.

## ADK / asynchronous execution decision

Retain the current direct SDK bridge for this candidate. The verified read-back protocol relies on exact transcript/turn-complete events, cancellation invalidation, revision-bound confirmation and serialized mutation/CAS. Current NON_BLOCKING flag controls declared function behavior and WHEN_IDLE response scheduling, but the Python loop still awaits each tool call sequentially and cancellation events do not roll back committed operations. This is not parallel execution or true cancellation safety. Do not enable it for release without testing. ADK run_live would change session/event lifecycle and function dispatch; migration must preserve native audio, exact read-back text/audio completion, barge-in invalidation, session resume, patient isolation and durable receipts. Evaluate in a separate branch with fake providers first, then matched approved live tests; only genuinely independent read-only tools may be candidates for concurrency. Never parallelize patient mutation, save, referral or external action authorization. No ADK dependency or runtime change introduced here.

## Aggregate analytics

GET /api/observability/export requires a scoped admin session. It returns only fixed histogram names and bounded counts, UTC snapshot day and a content hash. Includes TTFA, barge-in, RMS tail, post-VAD, WebSocket RTT, playback scheduling and estimated saved-visit cost. No transcript, audio, clinical values, patient name, workspace/session/visit ID, phone, raw timestamps, free text, access token or raw audit export. Suppress metrics with fewer than five samples; coarse buckets are not differential privacy or anonymization. Metrics are browser-reported diagnostic samples, not audited clinical performance; saved-visit cost is an estimate and may be incomplete. Repeated snapshots overlap and differencing can reveal counts. Only synthetic data, private analytics, no publication of individual/small-cohort data. Source metrics may be ephemeral, bounded to the store's retained window, and not a complete billing history.

Admin can save the JSON response using browser developer tools while logged in; keep private, never export the cookie. The operator loader uses a separate ADC identity with BigQuery jobUser on the billing project and table-scoped data edit plus dataset/table metadata read as required; no BigQuery permission needed for the web runtime. Pre-create a private regional dataset and an empty table using deploy/observability_schema.json, REQUIRED fields in specified order, with approved retention, access restrictions and CMEK if supported/configured. Do not automatically create/overwrite resources. Set a dataset/table expiration policy and review IAM; the loader verifies schema and region, not policy compliance.

Install deploy/requirements-observability.txt on an approved private runner. Plan (no cloud calls):
    python scripts/export_observability.py snapshot.json --destination PROJECT.DATASET.TABLE --location asia-south1

After explicit approval append --approve-cloud-write. The load job uses fixed schema, CREATE_NEVER, WRITE_APPEND, deterministic job ID tied to destination/location/snapshot hash and receipt verification; retry the same exact snapshot on timeout. No blind replacement job. Job ID deduplication is subject to BigQuery job retention, and distinct snapshots overlap; this is not exactly-once streaming telemetry. Do not sum snapshots as distinct events. No automatic publisher, Pub/Sub worker, cross-workspace collection or invoice reconciliation. For optional Looker Studio use private table access, select one snapshot ID, display histogram bucket counts and label estimated INR cost; no public sharing. Validate actual provider receipt, table readback, regional configuration, retention and permissions before acceptance.

## Release evidence
Normal CI uses mocked credentials/client and local synthetic histograms, load job doubles, and stub gcloud. No real Vertex/BQ calls. Validate default developer build, approved Vertex Live and offline smoke, no-key runtime identity, exact endpoint and model, actual cloud FHIR round trip, BQ aggregate load and same-job replay, role isolation, and private Looker if chosen. Monitor Cloud Run errors/latency/concurrency and quotas in existing Cloud Monitoring; no new monitoring resource is provisioned. Avoid logging raw tool args or clinical content externally. Current one-instance deployment limits throughput and single-instance failure recovery; load test before scaling. No regulatory compliance claim.

References:
- https://googleapis.github.io/python-genai/genai.html
- https://docs.cloud.google.com/gemini/platform/resources/locations
- https://docs.cloud.google.com/gemini/platform/resources/data-residency
- https://docs.cloud.google.com/gemini/platform/resources/supported-capabilities
- https://google.github.io/agents-cli/cli/
- https://docs.cloud.google.com/bigquery/docs/running-jobs
- https://docs.cloud.google.com/bigquery/docs/batch-loading-data
