#!/usr/bin/env bash
# One-time Google Cloud infrastructure for BSK-Cloud:
#   Artifact Registry, GKE cluster (e2-standard-4 node pool, Workload Identity),
#   Cloud SQL for PostgreSQL, a GCS results bucket with CORS, a Google service
#   account bound to the Kubernetes service account, and KEDA.
#
# Usage: cp deploy/gke/env.example deploy/gke/env && $EDITOR deploy/gke/env
#        deploy/gke/setup.sh
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
source ./env
GSA_EMAIL="${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT_ID"
gcloud services enable container.googleapis.com sqladmin.googleapis.com artifactregistry.googleapis.com \
  storage.googleapis.com iamcredentials.googleapis.com cloudbuild.googleapis.com

echo "== Artifact Registry"
gcloud artifacts repositories describe bsk-cloud --location "$REGION" >/dev/null 2>&1 ||
  gcloud artifacts repositories create bsk-cloud --repository-format=docker --location "$REGION"

echo "== GKE cluster"
gcloud container clusters describe "$CLUSTER" --zone "$ZONE" >/dev/null 2>&1 ||
  gcloud container clusters create "$CLUSTER" --zone "$ZONE" \
    --machine-type "$NODE_MACHINE" --num-nodes "$NODE_MIN" \
    --enable-autoscaling --min-nodes "$NODE_MIN" --max-nodes "$NODE_MAX" \
    --workload-pool "${PROJECT_ID}.svc.id.goog" --release-channel regular
gcloud container clusters get-credentials "$CLUSTER" --zone "$ZONE"

echo "== Cloud SQL (PostgreSQL 16)"
gcloud sql instances describe "$SQL_INSTANCE" >/dev/null 2>&1 ||
  gcloud sql instances create "$SQL_INSTANCE" --database-version POSTGRES_16 --tier "$SQL_TIER" \
    --region "$REGION" --storage-auto-increase
gcloud sql databases describe bskcloud --instance "$SQL_INSTANCE" >/dev/null 2>&1 ||
  gcloud sql databases create bskcloud --instance "$SQL_INSTANCE"
DB_PASS_FILE=.db-password
[ -f "$DB_PASS_FILE" ] || openssl rand -hex 16 > "$DB_PASS_FILE"
gcloud sql users create bsk --instance "$SQL_INSTANCE" --password "$(cat "$DB_PASS_FILE")" 2>/dev/null ||
  gcloud sql users set-password bsk --instance "$SQL_INSTANCE" --password "$(cat "$DB_PASS_FILE")"

echo "== Results bucket"
gcloud storage buckets describe "gs://$BUCKET" >/dev/null 2>&1 ||
  gcloud storage buckets create "gs://$BUCKET" --location "$REGION" --uniform-bucket-level-access
# The browser fetches telemetry previews straight from the bucket via signed URLs.
gcloud storage buckets update "gs://$BUCKET" --cors-file=../k8s/overlays/gke/gcs-cors.json
# Expire outputs after 30 days to bound storage cost.
cat > /tmp/bsk-lifecycle.json <<'EOF'
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30}}]}
EOF
gcloud storage buckets update "gs://$BUCKET" --lifecycle-file=/tmp/bsk-lifecycle.json

echo "== Service account + Workload Identity"
gcloud iam service-accounts describe "$GSA_EMAIL" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$GSA_NAME" --display-name "BSK-Cloud workloads"
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member "serviceAccount:$GSA_EMAIL" \
  --role roles/storage.objectAdmin >/dev/null
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:$GSA_EMAIL" \
  --role roles/cloudsql.client --condition=None >/dev/null
# Signed URLs without a key file: the pod signs through IAM signBlob as itself.
gcloud iam service-accounts add-iam-policy-binding "$GSA_EMAIL" --member "serviceAccount:$GSA_EMAIL" \
  --role roles/iam.serviceAccountTokenCreator >/dev/null
gcloud iam service-accounts add-iam-policy-binding "$GSA_EMAIL" --role roles/iam.workloadIdentityUser \
  --member "serviceAccount:${PROJECT_ID}.svc.id.goog[bsk-cloud/bsk-cloud]" >/dev/null

echo "== KEDA"
helm repo add kedacore https://kedacore.github.io/charts >/dev/null 2>&1 || true
helm repo update >/dev/null
helm upgrade --install keda kedacore/keda --namespace keda --create-namespace --wait

echo "Infrastructure ready. Next: deploy/gke/deploy.sh"
