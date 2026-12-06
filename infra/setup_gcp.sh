#!/usr/bin/env bash
# One-time project setup: APIs, Artifact Registry, least-privilege runtime service account, secrets.
# Idempotent: safe to re-run. Secrets are generated randomly and piped straight into Secret Manager;
# they are never printed, written to disk or committed.
source "$(dirname "$0")/common.sh"

log "Enabling APIs in ${PROJECT_ID}"
gcloud services enable --project "$PROJECT_ID" \
  run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  aiplatform.googleapis.com secretmanager.googleapis.com discoveryengine.googleapis.com cloudtrace.googleapis.com \
  storage.googleapis.com logging.googleapis.com

log "Artifact Registry repo ${AR_REPO} (${REGION})"
gcloud artifacts repositories describe "$AR_REPO" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud artifacts repositories create "$AR_REPO" --repository-format docker --location "$REGION" \
    --project "$PROJECT_ID" --description "Ziantrix VoiceHR images"

log "Runtime service account ${RUNTIME_SA}"
gcloud iam service-accounts describe "$RUNTIME_SA" --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud iam service-accounts create "$RUNTIME_SA_NAME" --project "$PROJECT_ID" --display-name "VoiceHR Cloud Run runtime"

# Least privilege: call Gemini on Vertex AI, query Vertex AI Search, write logs.
# Secret access is granted per secret below, not project-wide.
for role in roles/aiplatform.user roles/discoveryengine.viewer roles/logging.logWriter roles/cloudtrace.agent; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:${RUNTIME_SA}" \
    --role "$role" --condition None --quiet >/dev/null
done

# Cloud Build runs as the default compute SA on new projects: it must push images and write build logs.
BUILD_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
for role in roles/artifactregistry.writer roles/logging.logWriter roles/storage.objectViewer; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member "serviceAccount:${BUILD_SA}" \
    --role "$role" --condition None --quiet >/dev/null
done

rand48() { openssl rand -base64 48 | tr -d '\n'; }
create_secret() { # name
  local name="$1"
  if ! gcloud secrets describe "$name" --project "$PROJECT_ID" >/dev/null 2>&1; then
    log "Creating secret ${name}"
    # Stored only in the deployment region (data residency), not replicated worldwide.
    rand48 | gcloud secrets create "$name" --project "$PROJECT_ID" --replication-policy user-managed       --locations "$REGION" --data-file=-
  else
    log "Secret ${name} exists (kept)"
  fi
  gcloud secrets add-iam-policy-binding "$name" --project "$PROJECT_ID" \
    --member "serviceAccount:${RUNTIME_SA}" --role roles/secretmanager.secretAccessor --quiet >/dev/null
}
create_secret voicehr-session-secret
create_secret voicehr-hash-salt

# ---------------------------------------------------------------- privacy and retention (docs/PRIVACY.md)
AUDIT_RETENTION_DAYS="${AUDIT_RETENTION_DAYS:-400}"  # DPDP Rules 6(1)(e) and 8(3): keep logs at least one year
LOG_BUCKET="${LOG_BUCKET:-voicehr-logs}"
LOG_FILTER='resource.type="cloud_run_revision" AND resource.labels.service_name=("'"$BACKEND_SERVICE"'" OR "'"$FRONTEND_SERVICE"'")'

log "Log bucket ${LOG_BUCKET} in ${REGION}, ${AUDIT_RETENTION_DAYS} days"
if gcloud logging buckets describe "$LOG_BUCKET" --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; then
  gcloud logging buckets update "$LOG_BUCKET" --location "$REGION" --project "$PROJECT_ID"     --retention-days "$AUDIT_RETENTION_DAYS" --quiet >/dev/null
else
  gcloud logging buckets create "$LOG_BUCKET" --location "$REGION" --project "$PROJECT_ID"     --retention-days "$AUDIT_RETENTION_DAYS" --description "VoiceHR app and audit logs (pseudonymous, no transcripts)"
fi
DEST="logging.googleapis.com/projects/${PROJECT_ID}/locations/${REGION}/buckets/${LOG_BUCKET}"
gcloud logging sinks describe voicehr-logs-sink --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud logging sinks create voicehr-logs-sink "$DEST" --project "$PROJECT_ID" --log-filter "$LOG_FILTER" --quiet
# Keep VoiceHR logs out of the global _Default bucket, so they live only in the regional bucket above.
gcloud logging sinks update _Default --project "$PROJECT_ID"   --add-exclusion "name=voicehr-regional,filter=${LOG_FILTER}" --quiet >/dev/null 2>&1 || true

log "Vertex AI: turn off prompt caching (no derived prompt data at rest; zero data retention)"
# Needs roles/aiplatform.admin. Default is DURABLE: cached prompt data at rest for up to 24 h.
curl -sS -f -X PATCH   -H "Authorization: Bearer $(gcloud auth print-access-token)" -H "Content-Type: application/json"   "https://${GEMINI_LOCATION:-asia-south1}-aiplatform.googleapis.com/v1/projects/${PROJECT_ID}/cacheConfig"   -d "{\"name\": \"projects/${PROJECT_ID}/cacheConfig\", \"disableCache\": true}" >/dev/null &&
  log "Vertex AI caching disabled" || warn "Could not disable Vertex AI caching (needs roles/aiplatform.admin)"

log "Done. Backend will be ${BACKEND_URL}, frontend ${FRONTEND_URL}"
