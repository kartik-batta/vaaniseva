#!/usr/bin/env bash
# Explicit one-time setup for an EXISTING service; no deploy, secret access, key creation or traffic changes.
set -euo pipefail
TARGET="${1:-}"
[[ "$TARGET" == prerelease || "$TARGET" == production ]] || { echo "Usage: bash deploy/setup_release_automation.sh prerelease|production --apply"; exit 1; }
[[ "${2:-}" == --apply ]] || { echo "No changes made. Review docs/RELEASE_AUTOMATION.md, then pass --apply."; exit 1; }
PROJECT=aquasense-ai-hackathon
REGION=asia-south1
NUMBER=756126119231
REPO=kartik-batta/vaaniseva
REPO_ID=1483320661
OWNER_ID=42069538
# Immutable subject format verified by the RC.2 federation retry.
SUBJECT="repo:kartik-batta@$OWNER_ID/vaaniseva@$REPO_ID:environment:$TARGET"
if [[ "$TARGET" == prerelease ]]; then
  SUFFIX=rc
  SERVICE=vaaniseva-rc
  TAG_PATTERN='^refs/tags/v[0-9]+[.][0-9]+[.][0-9]+-rc[.][1-9][0-9]*$'
else
  SUFFIX=prod
  SERVICE=vaaniseva
  TAG_PATTERN='^refs/tags/v[0-9]+[.][0-9]+[.][0-9]+$'
fi
POOL="vaaniseva-$SUFFIX-release"
DEPLOY_SA="$POOL@$PROJECT.iam.gserviceaccount.com"
IMAGE_REPO="vaaniseva-$SUFFIX-images"
[[ "$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')" == "$NUMBER" ]]
RUNTIME_SA="$(gcloud run services describe "$SERVICE" --project="$PROJECT" --region="$REGION" --format='value(spec.template.spec.serviceAccountName)')"
[[ -n "$RUNTIME_SA" ]]
if [[ "$TARGET" == prerelease ]]; then
  [[ "$RUNTIME_SA" == "vaaniseva-rc-runtime@$PROJECT.iam.gserviceaccount.com" ]] || { echo "Unexpected RC runtime identity"; exit 1; }
fi
# A new pool avoids modifying the old main-only provider.
# Strict numeric repository/owner identity, exact workflow, environment subject, and event/ref.
CONDITION="assertion.repository_id=='$REPO_ID' && assertion.repository_owner_id=='$OWNER_ID' && assertion.sub=='$SUBJECT' && assertion.workflow_ref=='$REPO/.github/workflows/deploy.yml@'+assertion.ref && ((assertion.event_name=='release' && assertion.ref.matches('$TAG_PATTERN')) || (assertion.event_name=='workflow_dispatch' && assertion.ref=='refs/heads/main'))"
gcloud iam service-accounts describe "$DEPLOY_SA" --project="$PROJECT" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$POOL" --project="$PROJECT" --display-name="VaaniSeva $TARGET release deployer"
gcloud artifacts repositories describe "$IMAGE_REPO" --project="$PROJECT" --location="$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$IMAGE_REPO" --project="$PROJECT" --location="$REGION" --repository-format=docker --description="VaaniSeva $TARGET release images"
gcloud iam workload-identity-pools describe "$POOL" --project="$PROJECT" --location=global >/dev/null 2>&1 ||
  gcloud iam workload-identity-pools create "$POOL" --project="$PROJECT" --location=global --display-name="VaaniSeva $TARGET releases"
if gcloud iam workload-identity-pools providers describe github --project="$PROJECT" --location=global --workload-identity-pool="$POOL" >/dev/null 2>&1; then
  # Do not overwrite a pre-existing policy. Refuse configuration drift.
  actual="$(gcloud iam workload-identity-pools providers describe github --project="$PROJECT" --location=global --workload-identity-pool="$POOL" --format='value(attributeCondition)')"
  [[ "$actual" == "$CONDITION" ]] || { echo "Existing provider condition differs; review manually"; exit 1; }
  issuer="$(gcloud iam workload-identity-pools providers describe github --project="$PROJECT" --location=global --workload-identity-pool="$POOL" --format='value(oidc.issuerUri)')"
  [[ "$issuer" == https://token.actions.githubusercontent.com ]]
else
  gcloud iam workload-identity-pools providers create-oidc github \
    --project="$PROJECT" --location=global --workload-identity-pool="$POOL" \
    --issuer-uri=https://token.actions.githubusercontent.com \
    --attribute-mapping=google.subject=assertion.sub --attribute-condition="$CONDITION"
fi
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA" --project="$PROJECT" \
  --member="principal://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/subject/$SUBJECT" \
  --role=roles/iam.workloadIdentityUser >/dev/null
gcloud run services add-iam-policy-binding "$SERVICE" --project="$PROJECT" --region="$REGION" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/run.developer >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" --project="$PROJECT" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/iam.serviceAccountUser >/dev/null
gcloud artifacts repositories add-iam-policy-binding "$IMAGE_REPO" --project="$PROJECT" --location="$REGION" \
  --member="serviceAccount:$DEPLOY_SA" --role=roles/artifactregistry.writer >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$DEPLOY_SA" \
  --role=roles/serviceusage.serviceUsageConsumer --condition=None >/dev/null
echo "GitHub environment: $TARGET"
echo "GCP_PROJECT=$PROJECT"
echo "RELEASE_DEPLOY_SA=$DEPLOY_SA"
echo "RELEASE_WIF_PROVIDER=projects/$NUMBER/locations/global/workloadIdentityPools/$POOL/providers/github"
echo "No deployment performed. Configure environment variables and tag protection before publishing."
