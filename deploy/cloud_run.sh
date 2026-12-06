#!/usr/bin/env bash
# One-command deploy of VaaniSeva to Cloud Run (VS-19).
#
#   GEMINI_API_KEY=... ./deploy/cloud_run.sh                 # private service (you sign in to reach it)
#   ALLOW_PUBLIC=true ./deploy/cloud_run.sh                  # public demo URL for judges (synthetic data only)
#   CREATE_FHIR_STORE=true ./deploy/cloud_run.sh             # also write visits to a Cloud Healthcare API FHIR store
#   DEPLOY_ONLY=true ./deploy/cloud_run.sh                   # CI: skip one-time setup (done by setup_github_deploy.sh)
#
# If the secret vaaniseva-access-code exists, the app requires that code (APP_ACCESS_CODE).
#
# Needs: gcloud signed in (gcloud auth login), a project with billing, run from the repo root.
set -euo pipefail

PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null)}"
REGION="${REGION:-asia-south1}"
SERVICE="${SERVICE:-vaaniseva}"
SECRET="${SECRET:-gemini-api-key}"
MODEL="${GEMINI_LIVE_MODEL:-gemini-3.8-live}"
ALLOW_PUBLIC="${ALLOW_PUBLIC:-false}"
CREATE_FHIR_STORE="${CREATE_FHIR_STORE:-false}"
DEPLOY_ONLY="${DEPLOY_ONLY:-false}"
ACCESS_SECRET="${ACCESS_SECRET:-vaaniseva-access-code}"
USE_ACCESS_CODE="${USE_ACCESS_CODE:-true}"
ANM_SECRET="${ANM_SECRET:-}"
ADMIN_SECRET="${ADMIN_SECRET:-}"
HEALTHCARE_LOCATION="${HEALTHCARE_LOCATION:-$REGION}"   # check Cloud Healthcare API region availability
DATASET="${DATASET:-vaaniseva}"
FHIR_STORE="${FHIR_STORE:-vaaniseva-fhir}"

[[ -n "$PROJECT" ]] || { echo "Set PROJECT or run: gcloud config set project <id>"; exit 1; }
[[ -f Dockerfile ]] || { echo "Run from the repository root"; exit 1; }

echo "Project $PROJECT · region $REGION · service $SERVICE · model $MODEL"
secrets="GEMINI_API_KEY=$SECRET:latest"
[[ "$USE_ACCESS_CODE" == "true" ]] || { echo "Secure demo requires APP_ACCESS_CODE"; exit 1; }
secrets+=",APP_ACCESS_CODE=$ACCESS_SECRET:latest"
[[ -z "$ANM_SECRET" ]] || secrets+=",APP_ANM_ACCESS_CODE=$ANM_SECRET:latest"
[[ -z "$ADMIN_SECRET" ]] || secrets+=",APP_ADMIN_ACCESS_CODE=$ADMIN_SECRET:latest"
[[ "$CREATE_FHIR_STORE" != "true" ]] || { echo "Shared cloud FHIR backend is not yet isolated; defer to VS-31"; exit 1; }
STATE_BACKEND="${STATE_BACKEND:-memory}"
FIRESTORE_DATABASE="${FIRESTORE_DATABASE:-"(default)"}"
FIRESTORE_COLLECTION="${FIRESTORE_COLLECTION:-vaaniseva_workspaces_v1}"
[[ "$STATE_BACKEND" == "memory" || "$STATE_BACKEND" == "firestore" ]] || { echo "Invalid STATE_BACKEND"; exit 1; }
database_pattern="^[a-zA-Z0-9_()-]+$"
[[ "$FIRESTORE_DATABASE" =~ $database_pattern && "$FIRESTORE_COLLECTION" =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "Invalid Firestore configuration"; exit 1; }
env_vars="GEMINI_LIVE_MODEL=$MODEL,APP_TIMEZONE=Asia/Kolkata,AGENT_LANGUAGE=hi-IN,FHIR_BACKEND=local,STATE_BACKEND=$STATE_BACKEND"
if [[ "$STATE_BACKEND" == "firestore" ]]; then
  env_vars+=",FIRESTORE_PROJECT=$PROJECT,FIRESTORE_DATABASE=$FIRESTORE_DATABASE,FIRESTORE_COLLECTION=$FIRESTORE_COLLECTION"
fi

if [[ "$DEPLOY_ONLY" != "true" ]]; then
PROJECT_NUMBER="$(gcloud projects describe "$PROJECT" --format='value(projectNumber)')"
RUNTIME_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

apis=(run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com)
[[ "$CREATE_FHIR_STORE" == "true" ]] && apis+=(healthcare.googleapis.com)
gcloud services enable "${apis[@]}" --project "$PROJECT"

# Gemini API key lives in Secret Manager, never in the image or env files.
if ! gcloud secrets describe "$SECRET" --project "$PROJECT" >/dev/null 2>&1; then
  if [[ -z "${GEMINI_API_KEY:-}" ]]; then
    read -r -s -p "Gemini API key (stored in Secret Manager as $SECRET): " GEMINI_API_KEY; echo
  fi
  printf '%s' "$GEMINI_API_KEY" | gcloud secrets create "$SECRET" --project "$PROJECT" \
    --replication-policy=user-managed --locations="$REGION" --data-file=-
elif [[ -n "${GEMINI_API_KEY:-}" ]]; then
  printf '%s' "$GEMINI_API_KEY" | gcloud secrets versions add "$SECRET" --project "$PROJECT" --data-file=-
fi
gcloud secrets add-iam-policy-binding "$SECRET" --project "$PROJECT" \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor >/dev/null
if [[ "$USE_ACCESS_CODE" == "true" ]] && ! gcloud secrets describe "$ACCESS_SECRET" --project "$PROJECT" >/dev/null 2>&1; then
  code="$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')"
  printf '%s' "$code" | gcloud secrets create "$ACCESS_SECRET" --project "$PROJECT" \
    --replication-policy=user-managed --locations="$REGION" --data-file=-
  echo "Access code created in Secret Manager as $ACCESS_SECRET; retrieve it privately."
fi
[[ "$USE_ACCESS_CODE" == "true" ]] && gcloud secrets add-iam-policy-binding "$ACCESS_SECRET" --project "$PROJECT" \
  --member="serviceAccount:$RUNTIME_SA" --role=roles/secretmanager.secretAccessor >/dev/null
if [[ "$CREATE_FHIR_STORE" == "true" ]]; then
  gcloud healthcare datasets describe "$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" >/dev/null 2>&1 \
    || gcloud healthcare datasets create "$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT"
  gcloud healthcare fhir-stores describe "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" \
      --project "$PROJECT" >/dev/null 2>&1 \
    || gcloud healthcare fhir-stores create "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" \
      --version=R4 --enable-update-create --project "$PROJECT"
  gcloud healthcare fhir-stores add-iam-policy-binding "$FHIR_STORE" --dataset="$DATASET" \
    --location="$HEALTHCARE_LOCATION" --project "$PROJECT" \
    --member="serviceAccount:$RUNTIME_SA" --role=roles/healthcare.fhirResourceEditor >/dev/null
  env_vars="GEMINI_LIVE_MODEL=$MODEL,APP_TIMEZONE=Asia/Kolkata,AGENT_LANGUAGE=hi-IN,FHIR_BACKEND=gcp"
  env_vars+=",FHIR_STORE_PATH=projects/$PROJECT/locations/$HEALTHCARE_LOCATION/datasets/$DATASET/fhirStores/$FHIR_STORE"
fi
fi  # end of one-time setup

auth_flag="--no-allow-unauthenticated"
[[ "$ALLOW_PUBLIC" == "true" ]] && auth_flag="--allow-unauthenticated"

# One instance: the prototype keeps dashboard state in memory. WebSockets need session affinity
# and a long request timeout (Live sessions run up to ~15 minutes).
gcloud run deploy "$SERVICE" --source . --project "$PROJECT" --region "$REGION" \
  --set-secrets "$secrets" --set-env-vars "$env_vars" \
  --min-instances 1 --max-instances 1 --concurrency 50 --cpu 1 --memory 1Gi \
  --session-affinity --timeout 3600 --no-cpu-throttling "$auth_flag"

URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT" --region "$REGION" --format='value(status.url)')"
echo
echo "Deployed: $URL"
echo "Health:   curl $URL/api/health"
[[ "$ALLOW_PUBLIC" == "true" ]] || echo "Private service. To test: gcloud run services proxy $SERVICE --region $REGION --project $PROJECT"
