#!/usr/bin/env bash
# Builds the backend with Cloud Build and deploys it to Cloud Run.
# Voice sessions are long-lived WebSockets: 60 min request timeout, session affinity, request-based billing
# (an open WebSocket is an active request, so CPU stays allocated for the whole call),
# min 1 instance (no cold start mid-call). Sessions, pending actions and WS tickets live in memory, so
# max instances defaults to 1 (see docs/ARCHITECTURE.md, "Scaling").
source "$(dirname "$0")/common.sh"

MOCK_HRMS="${MOCK_HRMS:-true}"
TAG="${TAG:-$(date +%Y%m%d-%H%M%S)}"
IMAGE="${IMAGE_BASE}/backend:${TAG}"

log "Building ${IMAGE}"
gcloud builds submit "${ROOT_DIR}/backend" --project "$PROJECT_ID" --region "$REGION" --tag "$IMAGE"

# '|' as the list delimiter so FRONTEND_ORIGINS can hold commas and PRIVACY_CONTACT an '@'.
ENV_VARS="^|^ENV=prod|LOG_LEVEL=INFO|COOKIE_SECURE=true|MOCK_HRMS=${MOCK_HRMS}"
ENV_VARS+="|TRACE_EXPORTER=${TRACE_EXPORTER:-gcp}|TRACE_SAMPLE_RATIO=${TRACE_SAMPLE_RATIO:-1.0}"
ENV_VARS+="|GOOGLE_CLOUD_PROJECT=${PROJECT_ID}|GEMINI_LOCATION=${GEMINI_LOCATION:-asia-south1}"
ENV_VARS+="|GEMINI_LIVE_MODEL=${GEMINI_LIVE_MODEL:-gemini-3.8-live}"
# Privacy by default: no Live session resumption (Google would keep session audio up to 24 h).
ENV_VARS+="|LIVE_SESSION_RESUMPTION=${LIVE_SESSION_RESUMPTION:-false}"
ENV_VARS+="|CONFIRM_CLASSIFIER=${CONFIRM_CLASSIFIER:-gemini}|CONFIRM_CLASSIFIER_MODEL=${CONFIRM_CLASSIFIER_MODEL:-gemini-3.5-flash-lite}"
ENV_VARS+="|AUDIT_RETENTION_DAYS=${AUDIT_RETENTION_DAYS:-400}|LOG_REGION=${REGION}"
if [[ -n "${PRIVACY_CONTACT:-}" ]]; then ENV_VARS+="|PRIVACY_CONTACT=${PRIVACY_CONTACT}"; fi
if [[ -n "${PRIVACY_CONTROLLER:-}" ]]; then ENV_VARS+="|PRIVACY_CONTROLLER=${PRIVACY_CONTROLLER}"; fi
ENV_VARS+="|PUBLIC_WS_URL=${BACKEND_WS_URL}"
ENV_VARS+="|FRONTEND_ORIGINS=${FRONTEND_URL}${EXTRA_FRONTEND_ORIGINS:+,${EXTRA_FRONTEND_ORIGINS}}"
if [[ -n "${HRMS_BASE_URL:-}" ]]; then ENV_VARS+="|HRMS_BASE_URL=${HRMS_BASE_URL}"; fi
if [[ -n "${HRMS_TENANT_SLUG:-}" ]]; then ENV_VARS+="|HRMS_TENANT_SLUG=${HRMS_TENANT_SLUG}"; fi
if [[ -n "${VERTEX_SEARCH_SERVING_CONFIG:-}" ]]; then
  ENV_VARS+="|VERTEX_SEARCH_SERVING_CONFIG=${VERTEX_SEARCH_SERVING_CONFIG}"
fi

log "Deploying ${BACKEND_SERVICE} to ${REGION}"
gcloud run deploy "$BACKEND_SERVICE" --project "$PROJECT_ID" --region "$REGION" --image "$IMAGE" \
  --service-account "$RUNTIME_SA" --allow-unauthenticated \
  --min-instances "${MIN_INSTANCES:-1}" --max-instances "${MAX_INSTANCES:-1}" \
  --cpu 1 --memory 1Gi --concurrency 40 --timeout 3600 --session-affinity --cpu-throttling --cpu-boost \
  --set-env-vars "$ENV_VARS" \
  --set-secrets "SESSION_SECRET=voicehr-session-secret:latest,HASH_SALT=voicehr-hash-salt:latest"

log "Backend live: ${BACKEND_URL}"
curl -fsS "${BACKEND_URL}/health" && echo || echo "Health check failed (if 403: the service is not public yet, see README \"Public access\")"
