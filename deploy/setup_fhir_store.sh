#!/usr/bin/env bash
# Explicit one-time provisioning; never invoked by deploy.yml.
set -euo pipefail
: "${PROJECT:?Set approved synthetic-only project}"
: "${HEALTHCARE_LOCATION:?Set approved Healthcare API location}"
: "${DATASET:?Set dedicated synthetic dataset}"
: "${FHIR_STORE:?Set dedicated synthetic R4 store}"
: "${RUNTIME_SA:?Set dedicated runtime service account email}"
: "${FHIR_IAM_ROLE:?Set pre-created project custom role resource name}"
[[ "$FHIR_IAM_ROLE" == "projects/$PROJECT/roles/"* ]] || { echo "Use an approved project custom role"; exit 1; }
[[ "${CONFIRM_SYNTHETIC_SETUP:-}" == "yes" ]] || { echo "Explicit CONFIRM_SYNTHETIC_SETUP=yes required"; exit 1; }
gcloud services enable healthcare.googleapis.com --project "$PROJECT"
gcloud healthcare datasets describe "$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" >/dev/null 2>&1 || gcloud healthcare datasets create "$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT"
gcloud healthcare fhir-stores describe "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" >/dev/null 2>&1 || gcloud healthcare fhir-stores create "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" --version=R4 --enable-update-create
# Refuse incompatible existing stores; do not mutate their safety configuration.
gcloud healthcare fhir-stores describe "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" --format=json | python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("version")=="R4" and d.get("enableUpdateCreate") is True and not d.get("disableReferentialIntegrity") and not d.get("disableResourceVersioning") else "Incompatible store: R4, update-create, referential integrity and versioning required")'
gcloud healthcare fhir-stores add-iam-policy-binding "$FHIR_STORE" --dataset="$DATASET" --location="$HEALTHCARE_LOCATION" --project "$PROJECT" --member="serviceAccount:$RUNTIME_SA" --role="$FHIR_IAM_ROLE" >/dev/null
printf 'FHIR_STORE_PATH=projects/%s/locations/%s/datasets/%s/fhirStores/%s\n' "$PROJECT" "$HEALTHCARE_LOCATION" "$DATASET" "$FHIR_STORE"
