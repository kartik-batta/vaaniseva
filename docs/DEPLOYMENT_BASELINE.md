# Deployment baseline and rollback runbook — 2026-12-13

Refs #37 and #49. Operator-supplied Cloud Shell output, transcribed from screenshots on 2026-12-13. Read-only observation, not an independent cloud attestation, backup, rollback rehearsal or authorization to change traffic. Synthetic-data prototype only.

## Observed serving baseline

Project: `aquasense-ai-hackathon`, region: `asia-south1`.

| Field | Pre-release | Production |
|---|---|---|
| Service | vaaniseva-rc | vaaniseva |
| Ready and serving revision | vaaniseva-rc-00004-xam | vaaniseva-00004-v8q |
| Traffic | 100% | 100% |
| Creation timestamp UTC | 2026-12-13T10:56:42.161423Z | 2026-12-06T14:20:42.250753Z |
| Health response | ok=true | ok=true |
| Gemini model/configured | gemini-3.8-live / true | gemini-3.8-live / true |
| Build SHA hint | eb91ef8174fa088a855fc5b177307a351477794b (matches RC.3) | Not returned |
| State / FHIR | memory / local | Not returned |
| Model backend / inference location verified | developer_api / false | Not returned |

In both revision descriptions the configured digest and status imageDigest matched:

- RC: `asia-south1-docker.pkg.dev/aquasense-ai-hackathon/vaaniseva-rc-images/vaaniseva@sha256:703ff607b04d103821c96e2bad55833efaeb1689bcaa13870625f46d315e2b9e`
- Production: `asia-south1-docker.pkg.dev/aquasense-ai-hackathon/cloud-run-source-deploy/vaaniseva@sha256:a5c0ffaf226f2d87980278a46d7f20931006153a1098d21f3ef4a3889c44f283`

The RC build hint matches the RC.3 source; it is not independent image-to-source attestation. Reconcile registry/build provenance separately. Current production revision differs from the historical v0.1.0 revision recorded in RELEASE_MANAGEMENT.md; do not assume the same source SHA. Production health omits the build SHA and backend fields. Investigate historical Cloud Build/deploy records before making a production provenance claim. No functional voice or clinical readiness follows from health. Memory state is volatile; local FHIR does not demonstrate durable cloud writes or ABDM conformance. RC.4 deployment [49135816075](https://github.com/kartik-batta/vaaniseva/actions/runs/49135816075) stopped at prepare, and the deploy job was skipped. No RC.4 runtime rollout is evidenced.

## Restricted backup (partial local snapshot created; durable backup pending)

Use authorized Cloud Shell. Never upload snapshots to Git, chat, public artifacts or shared storage. The following read-only describe commands plus local file creation capture an allowlist of revision/traffic/configuration fields and environment-variable **names and secret references only**, excluding literal environment values and arbitrary annotations. Review outputs privately for sensitive metadata; use organization-approved encrypted access-controlled storage with retention and recovery access. These are partial configuration snapshots, not full restore manifests or data backups.

```bash
set -e
umask 077
PROJECT=aquasense-ai-hackathon
REGION=asia-south1
DIR=$(mktemp -d "$HOME/vaaniseva-baseline.XXXXXXXX")
for pair in vaaniseva-rc:vaaniseva-rc-00004-xam vaaniseva:vaaniseva-00004-v8q; do
  SERVICE=${pair%%:*}
  REVISION=${pair#*:}
  gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" \
    --format=json | jq '{name:.metadata.name,traffic:.status.traffic,latestReady:.status.latestReadyRevisionName}' > "$DIR/$SERVICE-traffic.json"
  gcloud run revisions describe "$REVISION" --project="$PROJECT" --region="$REGION" \
    --format=json | jq '{name:.metadata.name,created:.metadata.creationTimestamp,imageDigest:.status.imageDigest,serviceAccount:.spec.serviceAccountName,containerConcurrency:.spec.containerConcurrency,timeoutSeconds:.spec.timeoutSeconds,containers:[.spec.containers[]|{image,resources,ports,env:[.env[]?|{name,secretRef:.valueFrom.secretKeyRef}]}]}' > "$DIR/$REVISION-config.json"
done
(cd "$DIR" && sha256sum *.json > SHA256SUMS)
printf 'Restricted partial snapshot: %s\n' "$DIR"
```

Review service scaling, ingress, network, IAM, volume bindings and nonsecret configuration separately in restricted storage; do not export secret payloads. The owner previously deferred independent image backup. Check registry retention and digest availability, preserve both revisions and images, and record recovery limitations. Local files alone do not meet durable backup requirements. No patient data in these snapshots.

## Rollback procedure (only with explicit environment-specific owner approval)

1. Stop concurrent deploys/traffic changes. Identify the incident, current traffic, intended rollback target and data impact. Recheck the recorded revision still exists, is Ready and has the exact expected digest. Confirm image retention and authorized rollback access; stop on mismatch.
2. Rehearse in approved isolated nonproduction environment first. Do not execute the following commands for routine documentation or to bypass any release gate. They refer to the observed 2026-12-13 baselines, not automatically the best targets for future incidents.
3. If an approved subsequent rollout requires reverting traffic to these verified baselines, execute **only** the command for the affected environment:

```bash
# PRE-RELEASE ONLY — explicit approval required
gcloud run services update-traffic vaaniseva-rc \
  --project=aquasense-ai-hackathon --region=asia-south1 \
  --to-revisions=vaaniseva-rc-00004-xam=100

# PRODUCTION ONLY — separate explicit production approval required
gcloud run services update-traffic vaaniseva \
  --project=aquasense-ai-hackathon --region=asia-south1 \
  --to-revisions=vaaniseva-00004-v8q=100
```

4. Recheck service traffic, revision digest and health; verify unauthenticated protected API refusal, approved authenticated synthetic workflows and dashboard. Record incident, approver, timestamps, checks and result. If unavailable/unhealthy, stop and escalate for reviewed recovery; never move existing tags or weaken CI.
5. Traffic rollback does not restore in-memory work, persisted FHIR/Firestore data, or reverse external effects. A separate data recovery plan is required. No real healthcare actions or patient data.

## Remaining acceptance

- [x] Serving revisions and traffic captured from operator output.
- [x] Configured and resolved digests matched in operator output.
- [x] Health responses captured; RC.3 build hint matched.
- [ ] Independent build provenance (especially production).
- [x] Operator-reported partial local snapshot and SHA-256 checks (4/4), file mode 0600.
- [ ] Durable restricted backup, retrieved-copy integrity, remaining configuration and registry retention verification.
- [ ] Approved isolated rollback rehearsal.
- [ ] Exact-main functional acceptance and separate clinical/cloud release qualification.

No new deployment, production approval, paid model run or rollback is authorized.

## Snapshot integrity checkpoint (2026-12-13)

Operator screenshot reports all four JSON checksum checks OK; files and checksum manifest mode 0600. Local partial snapshot only. Durable storage, content review, full configuration, registry retention and isolated restore rehearsal remain unverified. Do not commit snapshot contents or location. See [V0.2.0_RELEASE_DECISION.md](V0.2.0_RELEASE_DECISION.md).
