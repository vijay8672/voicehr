#!/usr/bin/env bash
# Creates the Vertex AI Search (Agent Search / Discovery Engine) policy datastore and search app,
# imports docs/policies/*.html and prints the serving config to use as VERTEX_SEARCH_SERVING_CONFIG.
# Uses the discoveryengine v1 REST API with the caller's gcloud credentials. Idempotent.
source "$(dirname "$0")/common.sh"

LOCATION="${SEARCH_LOCATION:-global}"
DATASTORE_ID="${DATASTORE_ID:-voicehr-hr-policies}"
ENGINE_ID="${ENGINE_ID:-voicehr-policy-search}"
BUCKET="${POLICY_BUCKET:-${PROJECT_ID}-voicehr-policies}"
API="https://discoveryengine.googleapis.com/v1"
PARENT="projects/${PROJECT_ID}/locations/${LOCATION}/collections/default_collection"
TOKEN="$(gcloud auth print-access-token)"

call() { # method url [json-body]
  local args=(-sS -X "$1" "$2" -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json"
    -H "X-Goog-User-Project: ${PROJECT_ID}")
  if [[ $# -ge 3 ]]; then args+=(-d "$3"); fi
  curl "${args[@]}"
}
exists() { call GET "$1" | grep -q '"name"'; }

log "Uploading policy documents to gs://${BUCKET}/policies/"
gcloud storage buckets describe "gs://${BUCKET}" --project "$PROJECT_ID" >/dev/null 2>&1 ||
  gcloud storage buckets create "gs://${BUCKET}" --project "$PROJECT_ID" --location "$REGION" --uniform-bucket-level-access
gcloud storage cp "${ROOT_DIR}"/docs/policies/*.html "gs://${BUCKET}/policies/" --project "$PROJECT_ID"

log "Datastore ${DATASTORE_ID}"
if ! exists "${API}/${PARENT}/dataStores/${DATASTORE_ID}"; then
  call POST "${API}/${PARENT}/dataStores?dataStoreId=${DATASTORE_ID}" \
    '{"displayName":"VoiceHR HR policies","industryVertical":"GENERIC","solutionTypes":["SOLUTION_TYPE_SEARCH"],"contentConfig":"CONTENT_REQUIRED"}'
  echo
  for _ in $(seq 1 30); do exists "${API}/${PARENT}/dataStores/${DATASTORE_ID}" && break; sleep 4; done
fi

log "Importing documents (unstructured HTML)"
call POST "${API}/${PARENT}/dataStores/${DATASTORE_ID}/branches/default_branch/documents:import" \
  "{\"gcsSource\":{\"inputUris\":[\"gs://${BUCKET}/policies/*.html\"],\"dataSchema\":\"content\"},\"reconciliationMode\":\"FULL\"}"
echo

log "Search app ${ENGINE_ID} (Enterprise + LLM add-on: required for summaries with citations)"
if ! exists "${API}/${PARENT}/engines/${ENGINE_ID}"; then
  call POST "${API}/${PARENT}/engines?engineId=${ENGINE_ID}" \
    "{\"displayName\":\"VoiceHR policy search\",\"dataStoreIds\":[\"${DATASTORE_ID}\"],\"solutionType\":\"SOLUTION_TYPE_SEARCH\",\"searchEngineConfig\":{\"searchTier\":\"SEARCH_TIER_ENTERPRISE\",\"searchAddOns\":[\"SEARCH_ADD_ON_LLM\"]}}"
  echo
fi

log "Serving config (export as VERTEX_SEARCH_SERVING_CONFIG; indexing takes a few minutes):"
echo "${PARENT}/engines/${ENGINE_ID}/servingConfigs/default_search"
