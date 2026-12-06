#!/usr/bin/env bash
# One-time Google Cloud setup so GitHub Actions can deploy VaaniSeva without any stored cloud key.
#
# Run in Google Cloud Shell (https://shell.cloud.google.com), which already has gcloud and is signed in:
#   1. Open this file on GitHub, copy it, and in Cloud Shell run:  nano setup.sh   (paste, save)
#   2. bash setup.sh <your-gcp-project-id>
#
# It needs no copy of the repository. It:
#   - enables the APIs Cloud Run source deploys need
#   - stores the Gemini API key (you are prompted; input hidden) and a generated access code in Secret Manager
#   - lets the Cloud Run runtime read those two secrets and lets Cloud Build build the image
#   - creates a deployer service account with only the roles a source deploy needs
#   - creates Workload Identity Federation that trusts ONLY GitHub Actions runs from
#     kartik-batta/vaaniseva on the main branch (keyless: no JSON key is ever created)
#   - prints the four GitHub variables to add (they are identifiers, not secrets)
set -euo pipefail

PROJECT="${1:-${PROJECT:-$(gcloud config get-value project 2>/dev/null)}}"
REGION="${REGION:-asia-south1}"
REPO="${REPO:-kartik-batta/vaaniseva}"
POOL="${POOL:-github}"
PROVIDER="${PROVIDER:-vaaniseva}"
DEPLOYER="${DEPLOYER:-vaaniseva-deployer}"
GEMINI_SECRET="${GEMINI_SECRET:-gemini-api-key}"
ACCESS_SECRET="${ACCESS_SECRET:-vaaniseva-access-code}"

[[ -n "$PROJECT" ]] || { echo "Usage: bash setup.sh <gcp-project-id>"; exit 1; }
gcloud config set project "$PROJECT" >/dev/null
NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
RUNTIME_SA="${NUMBER}-compute@developer.gserviceaccount.com"
DEPLOY_SA="${DEPLOYER}@${PROJECT}.iam.gserviceaccount.com"
echo "Project $PROJECT ($NUMBER), region $REGION, repo $REPO"

echo "1/6 Enabling APIs"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

echo "2/6 Secrets"
if ! gcloud secrets describe "$GEMINI_SECRET" >/dev/null 2>&1; then
  read -r -s -p "Paste your Gemini API key (hidden): " key; echo
  printf '%s' "$key" | gcloud secrets create "$GEMINI_SECRET" --replication-policy=user-managed \
    --locations="$REGION" --data-file=-
  unset key
fi
if ! gcloud secrets describe "$ACCESS_SECRET" >/dev/null 2>&1; then
  code="$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')"
  printf '%s' "$code" | gcloud secrets create "$ACCESS_SECRET" --replication-policy=user-managed \
    --locations="$REGION" --data-file=-
  echo "   Team access code (share privately; it is also in Secret Manager as $ACCESS_SECRET): $code"
fi
for s in "$GEMINI_SECRET" "$ACCESS_SECRET"; do
  gcloud secrets add-iam-policy-binding "$s" --member="serviceAccount:$RUNTIME_SA" \
    --role=roles/secretmanager.secretAccessor >/dev/null
done

echo "3/6 Build permissions and image repository"
# Newer projects build source deploys as the runtime (compute) service account, which needs Cloud Run Builder.
gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$RUNTIME_SA" \
  --role=roles/run.builder --condition=None >/dev/null \
  || echo "   warning: could not grant roles/run.builder; if the first build fails with a permission error, grant it in IAM"
gcloud artifacts repositories describe cloud-run-source-deploy --location="$REGION" >/dev/null 2>&1 \
  || gcloud artifacts repositories create cloud-run-source-deploy --repository-format=docker --location="$REGION" \
       --description="Cloud Run source deployments"

echo "4/6 Deployer service account"
gcloud iam service-accounts describe "$DEPLOY_SA" >/dev/null 2>&1 \
  || gcloud iam service-accounts create "$DEPLOYER" --display-name="VaaniSeva GitHub deployer"
for role in roles/run.admin roles/cloudbuild.builds.editor roles/artifactregistry.writer roles/storage.admin \
            roles/serviceusage.serviceUsageConsumer roles/logging.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$DEPLOY_SA" --role="$role" \
    --condition=None >/dev/null
done
# The deployer may act as the runtime service account only (needed to deploy a service that runs as it).
gcloud iam service-accounts add-iam-policy-binding "$RUNTIME_SA" --member="serviceAccount:$DEPLOY_SA" \
  --role=roles/iam.serviceAccountUser >/dev/null

echo "5/6 Workload Identity Federation (GitHub OIDC, this repo's main branch only)"
gcloud iam workload-identity-pools describe "$POOL" --location=global >/dev/null 2>&1 \
  || gcloud iam workload-identity-pools create "$POOL" --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers describe "$PROVIDER" --location=global \
    --workload-identity-pool="$POOL" >/dev/null 2>&1 \
  || gcloud iam workload-identity-pools providers create-oidc "$PROVIDER" --location=global \
       --workload-identity-pool="$POOL" --display-name="VaaniSeva repo" \
       --issuer-uri="https://token.actions.githubusercontent.com" \
       --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
       --attribute-condition="assertion.repository=='${REPO}' && assertion.ref=='refs/heads/main'"
gcloud iam service-accounts add-iam-policy-binding "$DEPLOY_SA" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/${NUMBER}/locations/global/workloadIdentityPools/${POOL}/attribute.repository/${REPO}" \
  >/dev/null

echo "6/6 Done. In GitHub add these variables to the gemini-live environment (Settings > Environments)"
echo "    or as repository variables (Settings > Secrets and variables > Actions > Variables):"
echo
echo "   GCP_PROJECT       = $PROJECT"
echo "   GCP_REGION        = $REGION"
echo "   GCP_DEPLOY_SA     = $DEPLOY_SA"
echo "   GCP_WIF_PROVIDER  = projects/${NUMBER}/locations/global/workloadIdentityPools/${POOL}/providers/${PROVIDER}"
echo
echo "Then run Actions > Deploy to Cloud Run. The app stays behind the access code printed above."
