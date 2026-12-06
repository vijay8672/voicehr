#!/usr/bin/env bash
# Shared settings for the VoiceHR infra scripts. Override any value through the environment.
set -euo pipefail

: "${PROJECT_ID:?Set PROJECT_ID to your GCP project id (e.g. export PROJECT_ID=my-project)}"
REGION="${REGION:-asia-south1}"
AR_REPO="${AR_REPO:-voicehr}"
RUNTIME_SA_NAME="${RUNTIME_SA_NAME:-voicehr-runtime}"
RUNTIME_SA="${RUNTIME_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
BACKEND_SERVICE="${BACKEND_SERVICE:-voicehr-backend}"
FRONTEND_SERVICE="${FRONTEND_SERVICE:-voicehr-frontend}"
IMAGE_BASE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${AR_REPO}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
# Deterministic Cloud Run URLs (https://SERVICE-PROJECT_NUMBER.REGION.run.app), so each service can be
# configured with the other's URL before either one is deployed.
BACKEND_URL="${BACKEND_URL:-https://${BACKEND_SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app}"
FRONTEND_URL="${FRONTEND_URL:-https://${FRONTEND_SERVICE}-${PROJECT_NUMBER}.${REGION}.run.app}"
BACKEND_WS_URL="wss://${BACKEND_URL#https://}"

log() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
