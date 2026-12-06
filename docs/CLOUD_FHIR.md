# VS-31 — Verified Cloud Healthcare API publication

Status: candidate implementation, deterministic tests only. Cloud API round trip, region, IAM and actual ABDM profile conformance are not yet verified. Synthetic seed patients only. No clinical certification.

## Runtime contract

Local FHIR remains the authoritative workflow write alongside the confirmed draft revision, audit, incentives and mock outbox. The admin dashboard exposes Publish / reconcile for a committed visit when FHIR_BACKEND=gcp and STATE_BACKEND=firestore are configured. Stop the voice session first. POST /api/visits/{visit_id}/publish accepts only the current workspace's committed visit ID, never a user-supplied resource, URL or destination. GET /api/visits/{visit_id}/publication returns the scoped receipt. The default local mode performs no Cloud Healthcare calls. ASHA and ANM can see receipts, only admin can initiate publication. The legacy unscoped GcpFhirStore implementation is removed.

The server constructs the publication from the committed local bundle and matching save audit evidence; every resource ID is an opaque UUID derived from workspace and visit, with reference rewriting. Patient and Practitioner are synthetic minimal resources created within that transaction, not real ABHA records. Their IDs are deliberately per visit to avoid shared-resource overwrites and isolate the demo graph; this does not implement a longitudinal patient master. The supported cloud subset is Patient, Practitioner, Encounter, Observation and provisional Condition. The local referral Appointment, transport ServiceRequest and Communication remain simulated and are not exported. No raw audio, transcript, real phone or MCP identifier is exported. The visit's structured danger-sign screen and breastfeeding status are retained as observations, with no claim of complete clinical terminology mapping.

A durable immutable intent records the exact cloud transaction, SHA-256, destination and confirmed revision before the network call. A CAS-protected attempt lease prevents concurrent attempts for the same workspace visit. The API checks the R4 capability statement, reads exact resource IDs, validates resources using $validate, executes a transaction with client-assigned PUT IDs only if the graph is absent, then GETs every resource. Read-back matches clinical content exactly, ignoring only server-managed meta.versionId and meta.lastUpdated. If all resources already match, validate and reconcile without another transaction. Partial or mismatched results fail closed; never overwrite or delete them. Receipts become verified only after read-back and a durable receipt commit. A pending attempt, timeout or unknown result must be reconciled on the same visit; never start a duplicate visit to retry. A 180-second bounded attempt and 240-second lease are prototype limits. An external commit can still complete after a timeout; same IDs avoid new resource identities but remote versions may change on racing requests. This is not distributed exactly-once delivery, nor external atomicity with Firestore.

## Validation and limitations

Local checks enforce transaction shape, known resource types, unique identities, closed references, correct patient and encounter, observation value types and finite UCUM quantities, and provisional status for risk Conditions. This is not a complete HL7 validator. The actual cloud $validate operation (v1beta1 endpoint), transaction (v1), and GET round trip are required in an isolated R4 store. Validation errors or absent evidence block verification. Warnings are counted; clinician/terminology review is separate. Historical local bundles with missing required quantities or fields are not silently patched. Create a new synthetic demo record for testing.

By default unverified meta.profile declarations are omitted. FHIR_VALIDATE_ABDM=true selects candidate profiles from the published NRCeS ABDM 6.5.0 guide: Patient, Practitioner, Encounter, Condition, laboratory Observation for Hb, ObservationVitalSigns for BP/temperature/respiratory rate, and ObservationBodyMeasurement for weight. The corresponding StructureDefinitions and dependencies must already be installed; the release owner must verify the installed 6.5.0 package version. Gestational age, oedema, danger-sign and breastfeeding observations remain base-only pending mapping and terminology review; the receipt counts explicitly profiled and base-only resources separately. A validation error blocks publication, never silently downgrades a requested profile. No claim of complete women-health, document, WellnessRecord, Consent, or terminology conformance. The exact ABDM package and profile conformance must be approved and validated separately. ABHA identity verification, HIP/HIU consent exchange, document bundling/signature and ABDM M1/M2 certification are not implemented. A successful base-resource round trip is not ABDM certification.

References:
- https://docs.cloud.google.com/healthcare-api/docs/reference/rest/v1/projects.locations.datasets.fhirStores.fhir/executeBundle
- https://docs.cloud.google.com/healthcare-api/docs/reference/rest/v1beta1/projects.locations.datasets.fhirStores.fhir/Resource-validate
- https://docs.cloud.google.com/healthcare-api/docs/how-tos/fhir-profiles
- https://www.nrces.in/ndhm/fhir/r4/StructureDefinition-Observation.html
- https://nrces.in/ndhm/fhir/r4/6.5.0/StructureDefinition-ObservationVitalSigns.html
- https://nrces.in/ndhm/fhir/r4/6.5.0/StructureDefinition-ObservationBodyMeasurement.html

## Approved provisioning and release rehearsal (not executed)

Use a dedicated synthetic-only Google Cloud project/dataset/store and runtime service account. Confirm Healthcare API region availability and billing. A release owner creates the custom role from deploy/fhir_runtime_role.yaml (verify permission support and scope first), then runs deploy/setup_fhir_store.sh with explicit PROJECT, HEALTHCARE_LOCATION, DATASET, FHIR_STORE, RUNTIME_SA, FHIR_IAM_ROLE and CONFIRM_SYNTHETIC_SETUP=yes. This creates or checks the R4 store with update-create, reference integrity and versioning enabled, then binds the custom role at the store. No delete, search, bulk export or broad Healthcare editor role in the intended runtime permissions. The dedicated runtime also needs the approved Firestore, Secret Manager and Gemini permissions; deployment identity needs permission to act as runtime SA. No service-account key files. Use Application Default Credentials with cloud-healthcare scope. Cloud IAM is the trust boundary; this is app-level workspace isolation, not individual clinical IAM.

Set environment variables for the approved deployment workflow:
- STATE_BACKEND=firestore
- FHIR_BACKEND=gcp
- FHIR_STORE_PATH=projects/PROJECT/locations/LOCATION/datasets/DATASET/fhirStores/STORE
- GCP_RUNTIME_SA=dedicated service-account email
- ADMIN_SECRET=approved admin access-code secret name
- FHIR_VALIDATE_ABDM=false until profiles are installed and mapping reviewed

DEPLOY_ONLY=true passes runtime configuration for the existing store without creating resources. Provisioning is a separate manual operation. For acceptance: deploy to an isolated non-production service, log in as ASHA, record and confirm a new synthetic ANC and HBNC visit, switch to admin, publish each, inspect cloud validation/transaction/GET evidence and receipt. Repeat after restart and a simulated lost acknowledgement; verify same cloud IDs, no duplicate local ledger/outbox, and no cross-workspace visibility. Inspect installed ABDM profiles in a separate validation run. Capture exact commit and resource counts without secrets. No cloud calls in regular CI. Preserve v0.1.0, Firestore snapshot and cloud store during rollback; disabling publication does not remove prior cloud records. No real data.

Issue #43 and related #23 remain open pending actual validation, profile conformance evidence and approved running build.
