#!/usr/bin/env bash
# Delete everything setup.sh created (stops all billing for the project's BSK-Cloud resources).
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
source ./env
read -r -p "Delete cluster $CLUSTER, Cloud SQL $SQL_INSTANCE and bucket gs://$BUCKET? [y/N] " ok
[ "$ok" = "y" ] || exit 1
gcloud container clusters delete "$CLUSTER" --zone "$ZONE" --quiet || true
gcloud sql instances delete "$SQL_INSTANCE" --quiet || true
gcloud storage rm --recursive "gs://$BUCKET" || true
gcloud artifacts repositories delete bsk-cloud --location "$REGION" --quiet || true
gcloud iam service-accounts delete "${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" --quiet || true
