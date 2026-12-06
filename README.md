# Ziantrix VoiceHR

**Voice-first, agentic HR for frontline workers.** A shift worker says *"Naaku repu casual leave kavali"* and hears a read-back in their own mix of Telugu and English. They say *"avunu"*, and the request is filed in the Ziantrix HRMS under their own account. Their manager hears *"Priya ki leave approve karo?"* and approves it by voice. The whole round trip takes under a minute, with no app to learn and no form to fill.

Built on **Gemini Enterprise** (Gemini Enterprise Agent Platform, formerly Vertex AI) for **Build with Gemini** (Hack2skill × Google Cloud × YourStory), Problem Statement 02: Voice-Driven Agentic Workflow Automation. Judges: [docs/SUBMISSION.md](docs/SUBMISSION.md) maps each judging criterion to the evidence.

- **Safe, explainable yes/no**: the word rules decide first and a "no" always wins; a separate Gemini 3.5 Flash-Lite check handles the rest (99.2% accurate on 130 replies in three languages and scripts, zero false yeses).
- **Privacy by design** for the DPDP Act and GDPR: a notice before the mic opens, no stored audio, no emotion inference, and data download and erasure ([docs/PRIVACY.md](docs/PRIVACY.md)).

- **Native audio in and out** with **Gemini 3.8 Live on Vertex AI** (asia-south1). There is no separate speech-to-text or text-to-speech step, and no non-Google model anywhere.
- **Telugu, Hindi, English, Tenglish and Hinglish**. The agent mirrors the user's language, says relative dates in IST, and keeps replies short.
- **Safe writes**: two-phase confirmation enforced on the server (90 s TTL, an affirmative user turn after the read-back, correction cancels, idempotency key), plus an audit trail.
- **Grounded policy answers** from **Vertex AI Search**, with the HRMS policy API as fallback.
- **A separate service**: VoiceHR talks to the HRMS only over its public HTTP API, using the employee's own JWT, which stays on the server.

```mermaid
flowchart LR
  W[Worker / Manager<br/>browser mic + speaker] -- "PCM16 16 kHz ⇄ 24 kHz<br/>WebSocket (ticket)" --> B
  W -- "REST (HttpOnly cookie)" --> FE[Next.js 15 frontend<br/>Cloud Run]
  FE -- "/api rewrite" --> B
  subgraph B[VoiceHR backend · FastAPI · Cloud Run asia-south1]
    LV[Live bridge<br/>barge-in · resumption · TTFA]
    TL[Tools + validation<br/>dates · balances · blackouts]
    PA[Pending-action state machine<br/>read-back → yes → write]
  end
  LV <--> G[Gemini 3.8 Live<br/>Vertex AI · native audio · function calling]
  TL --> S[(Vertex AI Search<br/>HR policy datastore)]
  PA -- "employee JWT · Idempotency-Key<br/>source=voice_agent" --> H[(Ziantrix HRMS API)]
  H -- "notifies approvers" --> M[Manager]
```

## Deployed (asia-south1, project `ziantrix-voicehr`)

| Service | URL |
|---|---|
| Frontend | https://voicehr-frontend-669561561352.asia-south1.run.app (`/demo` is the split-screen view) |
| Backend | https://voicehr-backend-669561561352.asia-south1.run.app (`/health`, `/ready`, `/api/config`, `/metrics/summary`, `/ws/voice`) |

### Public access

The organization enforces **domain-restricted sharing** (`iam.allowedPolicyMemberDomains`), so `--allow-unauthenticated` cannot bind `allUsers`. Until a project owner decides how to open the services, both are deployed but **IAM-protected**. An org admin can choose one of two ways to make them public:

```bash
# A) Cloud Run's documented option for public services under domain-restricted sharing
gcloud run services update voicehr-backend  --region asia-south1 --no-invoker-iam-check
gcloud run services update voicehr-frontend --region asia-south1 --no-invoker-iam-check

# B) Or add a project-level exception to iam.allowedPolicyMemberDomains, then:
gcloud run services add-iam-policy-binding voicehr-backend  --region asia-south1 --member allUsers --role roles/run.invoker
gcloud run services add-iam-policy-binding voicehr-frontend --region asia-south1 --member allUsers --role roles/run.invoker
```

Cloud Run's front end reserves paths that end in `z`. On the deployed service, use `/health` and `/ready`. Locally, `/healthz` and `/readyz` also work.

## Run locally (MOCK HRMS)

Requirements: Conda (Anaconda or Miniconda), Node 20, and `gcloud auth application-default login` on a project with Vertex AI enabled. The backend runs on Python 3.13, both locally (conda env in `venv/`) and in the Cloud Run image.

```bash
# backend → http://localhost:8080   (from the repo root)
conda create -p venv python=3.13 -y                    # once
conda activate ./venv
pip install -r backend/requirements-dev.txt            # once (and after requirements change)
cd backend
cp .env.example .env                                   # set GOOGLE_CLOUD_PROJECT; MOCK_HRMS=true is the default
python main.py                                         # same as: uvicorn app.main:app --port 8080

# frontend → http://localhost:4000
cd frontend
npm ci
cp .env.example .env.local                             # BACKEND_URL=http://127.0.0.1:8080 (IPv4: "localhost" costs ~2 s per request on Windows)
npm run dev
```

Open http://localhost:4000. In mock mode, pick **Priya Reddy** (Telugu), **Ravi Kumar** or **Suresh Yadav** (Hindi), or the manager **Anil Sharma**. **/demo** shows employee and manager side by side. The mock HRMS ships with leave types, balances, a blackout week, holidays and two seeded requests. See [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md).

Without `GOOGLE_CLOUD_PROJECT`, everything except live voice works (lists, login, REST). The voice panel then reports `GEMINI_NOT_CONFIGURED`.

### Against the real HRMS

Set `MOCK_HRMS=false`, `HRMS_BASE_URL` and `HRMS_TENANT_SLUG`. Users sign in with their own HRMS credentials. To lock the models to the live schema:

```bash
HRMS_USERNAME=... HRMS_PASSWORD=... HRMS_TENANT_SLUG=... python -m scripts.sync_openapi   # writes app/hrms/openapi.staging.json
pytest tests/test_contract_openapi.py
```

## Configuration

All configuration comes from environment variables. See [backend/.env.example](backend/.env.example) and [frontend/.env.example](frontend/.env.example), which hold placeholders only. The main ones:

| Variable | Default | Purpose |
|---|---|---|
| `MOCK_HRMS` | `true` | Use the in-memory demo HRMS |
| `HRMS_BASE_URL`, `HRMS_TENANT_SLUG` | staging URL, empty | Real HRMS |
| `GOOGLE_CLOUD_PROJECT`, `GEMINI_LOCATION`, `GEMINI_LIVE_MODEL` | empty, `asia-south1`, `gemini-3.8-live` | Gemini Live on Vertex AI |
| `VAD_*` | HIGH / LOW / 200 ms / 500 ms | Start: catch soft speech (the browser already removes noise and echo). End: wait out short pauses |
| `VERTEX_SEARCH_SERVING_CONFIG`, `VERTEX_SEARCH_MODE` | empty (uses the HRMS policy API), `extractive` | Policy grounding |
| `TRACE_EXPORTER`, `TRACE_SAMPLE_RATIO` | `none` locally, `gcp` on Cloud Run; `1.0` | OpenTelemetry per-turn traces (`console` prints spans) |
| `CONFIRM_CLASSIFIER`, `CONFIRM_CLASSIFIER_MODEL` | `gemini`, `gemini-3.5-flash-lite` | Yes/no check for replies the word rules cannot place (`off` = rules only) |
| `LIVE_SESSION_RESUMPTION` | `false` | On: seamless reconnects, but Google keeps session audio up to 24 h |
| `PRIVACY_CONTACT`, `PRIVACY_CONTROLLER`, `PRIVACY_NOTICE_VERSION`, `AUDIT_RETENTION_DAYS` | empty, empty, `2026-12-05`, `400` | Privacy notice and retention, see [docs/PRIVACY.md](docs/PRIVACY.md) |
| `SESSION_SECRET`, `HASH_SALT` | dev values (refused in prod) | Cookie signing, log ID hashing. In Cloud Run these come from Secret Manager. |
| `FRONTEND_ORIGINS`, `PUBLIC_WS_URL`, `COOKIE_SECURE` | localhost | CORS, WebSocket origin check, WebSocket URL |
| `PENDING_ACTION_TTL_S`, `MAX_VOICE_SESSION_S` | 90, 900 | Safety limits |

## Deploy to Google Cloud

```bash
export PROJECT_ID=ziantrix-voicehr
bash infra/setup_gcp.sh             # APIs, Artifact Registry, runtime SA (least privilege), random secrets in Secret Manager
bash infra/setup_policy_search.sh   # GCS bucket, Vertex AI Search datastore + Enterprise engine, imports docs/policies
VERTEX_SEARCH_SERVING_CONFIG=projects/$PROJECT_ID/locations/global/collections/default_collection/engines/voicehr-policy-search/servingConfigs/default_search \
  bash infra/deploy_backend.sh      # Cloud Build → Cloud Run: min 1, session affinity, 3600 s timeout
bash infra/deploy_frontend.sh       # Next.js standalone, backend URL baked into rewrites + CSP
```

Cloud Run URLs are deterministic (`https://SERVICE-PROJECT_NUMBER.REGION.run.app`), so each service is configured with the other's URL before either one exists. Set a **budget alert** on the billing account. [docs/UNIT_ECONOMICS.md](docs/UNIT_ECONOMICS.md) estimates about $25 for the hackathon month.

## Tests

```bash
cd backend
pytest                    # unit + integration (MOCK): 181 passed, 14 skipped (gated)
ruff check . && mypy app  # clean
RUN_GEMINI_TESTS=1 pytest tests/test_staging_live.py -k gemini                                       # real Gemini Live
RUN_STAGING_TESTS=1 HRMS_USERNAME=... HRMS_PASSWORD=... HRMS_TENANT_SLUG=... pytest tests/test_staging_live.py   # staging HRMS

cd frontend
npm run type-check && npm run lint && npm run build
npx playwright test       # needs backend :8080 + frontend :4000 running (MOCK); fake mic via Chrome flags
```

The integration suite covers these flows end to end against the mock HRMS:

- Telugu leave filed with "avunu".
- Hindi insufficient balance with alternatives.
- Duplicate or overlapping requests.
- Blackout refusal, then escalation to HR.
- Correction mid-confirmation ("no, Monday").
- No write without a confirmation.
- A double "yes" stays idempotent.
- Manager approve and reject, with the employee told of the decision.
- An employee cannot use manager tools.
- A manager cannot act outside their own queue.
- Check-in and check-out.
- A clarifying question for an unclear request.
- Undo.
- Policy fallback.
- Invalid tool args.

The state-machine unit tests add these cases:

- Expiry after 90 s.
- A "yes" said before the read-back, or in the same turn as it, is refused.
- A replayed "yes" is refused.
- Barge-in during the read-back.
- A retryable failure keeps the same idempotency key.

Validation tests cover probation eligibility, half days, holidays and backdating.

## Gemini usage

| Gemini capability | Where it is used |
|---|---|
| **Gemini 3.8 Live, native audio to audio** (Vertex AI, asia-south1) | All listening and speaking. One model handles speech in, reasoning and speech out. ([backend/app/agent/live.py](backend/app/agent/live.py)) |
| **Function calling** (14 tools, `BLOCKING`) | Attendance, balances, leave types, policy, approvals, prepare/confirm/cancel/undo, escalate. Manager tools are declared only for managers. |
| **Automatic VAD + barge-in** (`START_OF_ACTIVITY_INTERRUPTS`, LOW end sensitivity, 500 ms silence) | Natural turn-taking on noisy shop floors. Users can interrupt the agent mid-read-back. |
| **Input and output transcription** | Live transcript UI, language detection, server-side confirmation check (the "yes" must be heard *after* the read-back), audit. |
| **Session resumption + `go_away` handling** | Calls longer than the ~10-minute connection limit continue seamlessly. |
| **Context window compression** (sliding window) | Long calls stay cheap and in context. |
| **Multilingual native voice** (`Kore`) | Telugu, Hindi, English and code-mixed replies in one voice. |
| **Vertex AI Search** (Enterprise, extractive answers with citations; optional Gemini summaries) | `get_leave_policy`: grounded answers from the HR policy documents, spoken by Gemini Live in the user's language (TTFA about 1.7–2.0 s). |
| **Vertex AI on Google Cloud** | ADC and service-account auth (no API keys), Cloud Run in the same region as the model. |

## Docs

- [PLAN.md](PLAN.md): research findings and build plan
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): design, the ADK decision, the audio pipeline, the confirmation state machine, scaling
- [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md): the 3-minute demo, including barge-in, correction and factory noise
- [docs/UNIT_ECONOMICS.md](docs/UNIT_ECONOMICS.md): measured tokens, cost per conversation, ROI
- [docs/SECURITY.md](docs/SECURITY.md): threat model and controls

## Limitations

- **Real HRMS not yet exercised**: staging credentials are pending. Endpoint paths beyond login and refresh are inferred, and the models are tolerant. `sync_openapi.py` and the contract test will confirm them.
- In-memory state on one instance (`max-instances=1`). Production needs Redis (see ARCHITECTURE.md).
- Leave withdrawal (`undo`) depends on the HRMS exposing a cancel endpoint (`HRMS_LEAVE_CANCEL_PATH`). Without it, the agent says it cannot undo and offers to escalate.
- Gemini's explicit VAD end-of-speech signal is requested but has not been observed on 3.8 in our tests. TTFA then falls back to a local energy and transcript estimate.
