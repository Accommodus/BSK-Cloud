#!/usr/bin/env bash
# Build and push the images, (re)create the Kubernetes secrets, and apply the
# GKE overlay. Safe to re-run; bump IMAGE_TAG in deploy/gke/env to roll out.
#
# Usage: deploy/gke/deploy.sh [--cloud-build]
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
source ./env
ROOT="$(cd ../.. && pwd)"
GSA_EMAIL="${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/bsk-cloud"
export PROJECT_ID REGION SQL_INSTANCE BUCKET GSA_EMAIL IMAGE_TAG

echo "== Images -> $REPO (tag $IMAGE_TAG)"
if [ "${1:-}" = "--cloud-build" ]; then
  for target in api worker; do
    gcloud builds submit "$ROOT" --config - <<EOF
steps:
  - name: gcr.io/cloud-builders/docker
    args: [build, -f, docker/Dockerfile, --target, $target, -t, $REPO/$target:$IMAGE_TAG, .]
images: [$REPO/$target:$IMAGE_TAG]
EOF
  done
else
  gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
  for target in api worker; do
    docker build -f "$ROOT/docker/Dockerfile" --target "$target" -t "$REPO/$target:$IMAGE_TAG" "$ROOT"
    docker push "$REPO/$target:$IMAGE_TAG"
  done
fi

echo "== Secrets"
kubectl create namespace bsk-cloud --dry-run=client -o yaml | kubectl apply -f -
[ -f .rabbit-password ] || openssl rand -hex 16 > .rabbit-password
[ -f .secret-key ] || openssl rand -hex 32 > .secret-key
[ -f .admin-key ] || echo "bsk_admin_$(openssl rand -hex 16)" > .admin-key
[ -f .demo-key ] || echo "bsk_demo_$(openssl rand -hex 12)" > .demo-key
DB_PASS="$(cat .db-password)"
RABBIT_PASS="$(cat .rabbit-password)"
kubectl -n bsk-cloud create secret generic bsk-secrets --dry-run=client -o yaml \
  --from-literal BSK_DATABASE_URL="postgresql+psycopg://bsk:${DB_PASS}@127.0.0.1:5432/bskcloud" \
  --from-literal BSK_AMQP_URL="amqp://bsk:${RABBIT_PASS}@rabbitmq:5672/%2F" \
  --from-literal BSK_RABBITMQ_MANAGEMENT_URL="http://bsk:${RABBIT_PASS}@rabbitmq:15672" \
  --from-literal RABBITMQ_DEFAULT_USER=bsk \
  --from-literal RABBITMQ_DEFAULT_PASS="$RABBIT_PASS" \
  --from-literal BSK_SECRET_KEY="$(cat .secret-key)" \
  --from-literal BSK_ADMIN_API_KEY="$(cat .admin-key)" \
  --from-literal BSK_DEMO_API_KEY="$(cat .demo-key)" | kubectl apply -f -

echo "== Manifests"
VARS='${PROJECT_ID} ${REGION} ${SQL_INSTANCE} ${BUCKET} ${GSA_EMAIL} ${IMAGE_TAG}'
kubectl kustomize ../k8s/overlays/gke | envsubst "$VARS" | kubectl apply -f -
# KEDA authenticates to the RabbitMQ management API with the generated password.
kubectl -n bsk-cloud create secret generic keda-rabbitmq --dry-run=client -o yaml \
  --from-literal host="http://bsk:${RABBIT_PASS}@rabbitmq.bsk-cloud.svc.cluster.local:15672/%2F" | kubectl apply -f -

kubectl -n bsk-cloud rollout status deploy/api --timeout=300s
kubectl -n bsk-cloud rollout status deploy/reconciler --timeout=300s
echo
echo "Waiting for the load balancer address..."
for _ in $(seq 1 60); do
  IP=$(kubectl -n bsk-cloud get svc api-public -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null || true)
  [ -n "$IP" ] && break
  sleep 5
done
echo "API:       http://${IP:-<pending>}/"
echo "Demo key:  $(cat .demo-key)"
echo "Admin key: deploy/gke/.admin-key"
