#!/usr/bin/env bash
# Builds the Next.js frontend (backend URL is baked into the rewrites and CSP at build time) and deploys it.
source "$(dirname "$0")/common.sh"

TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE="${IMAGE_BASE}/frontend:${TAG}"

log "Building ${IMAGE} against ${BACKEND_URL}"
gcloud builds submit "${ROOT_DIR}/frontend" --project "$PROJECT_ID" --region "$REGION" \
  --config "${ROOT_DIR}/frontend/cloudbuild.yaml" \
  --substitutions "_IMAGE=${IMAGE},_BACKEND_URL=${BACKEND_URL},_EXTRA_CONNECT_SRC=${BACKEND_WS_URL}"

log "Deploying ${FRONTEND_SERVICE} to ${REGION}"
gcloud run deploy "$FRONTEND_SERVICE" --project "$PROJECT_ID" --region "$REGION" --image "$IMAGE" \
  --service-account "$RUNTIME_SA" --allow-unauthenticated \
  --min-instances "${FRONTEND_MIN_INSTANCES:-0}" --max-instances "${FRONTEND_MAX_INSTANCES:-2}" \
  --cpu 1 --memory 512Mi --concurrency 80 --timeout 300

log "Frontend live: ${FRONTEND_URL}"
