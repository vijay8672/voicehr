# Ziantrix VoiceHR: build plan

Deadline: 6 Dec 2026, 23:59 IST (Hack2skill "Build with Google Gemini", PS-02).

## What we found before coding (2026-12-03)

| Topic | What we found | What it means for the build |
|---|---|---|
| Live model | `gemini-3.8-live` is GA on Vertex AI (now called Gemini Enterprise Agent Platform), released 24 Sep 2026. `gemini-live-2.5-flash-native-audio` **retires 13 Dec 2026**. | Use `gemini-3.8-live`. The 2.5 model is only a fallback setting. |
| Region | `gemini-3.8-live` runs in `asia-south1`, `us-central1` and the `us`/`eu` multi-regions. It is not on `global`. | Run the model **and** Cloud Run in `asia-south1` (Mumbai), close to the users. |
| Audio | Input is PCM16 mono at 16 kHz (`audio/pcm;rate=16000`), sent in 20–40 ms chunks. Output is PCM16 at 24 kHz. | The browser AudioWorklet resamples to 16k and sends 20 ms frames. Playback runs at 24k. |
| Session | A connection lasts about 10 min, and `go_away` arrives 60 s before it ends. Resumption handles are available. Sliding-window context compression is available. | Reconnect transparently with the resumption handle. Compression is on. |
| Tools | Function calling works. On Vertex, search tools **cannot** be mixed with function declarations. | Vertex AI Search becomes our own function tool (`get_leave_policy`) that calls the Discovery Engine API. |
| HRMS auth | Login is `POST /api/v1/auth/token`, form-encoded `username`/`password` (OAuth2 password flow). Errors come back as RFC 7807 problem+json. | `HRMSClient.login()` |
| HRMS schema | `/api/v1/openapi.json` needs a token, so we can't read it without credentials. | The models are tolerant (`extra="allow"`, camelCase and snake_case aliases). `scripts/sync_openapi.py` and `tests/test_contract_openapi.py` lock the models to the real schema once the credentials arrive. |

## Milestones

1. **HRMS layer.** A protocol, Pydantic models, an httpx client (retries, problem+json errors) and an in-memory fake seeded with Priya, Ravi, Suresh and manager Anil.
2. **Deterministic core.** Date resolution (te/hi/en, IST), language and affirmation detection, leave validation, and the two-phase confirmation state machine. Each comes with unit tests.
3. **Tools.** JSON-schema function declarations and a server-side `ToolExecutor` with role checks and an audit trail.
4. **Live gateway.** The browser WebSocket connects to `VoiceSession`, which connects to Gemini Live: audio both ways, barge-in, transcripts, tool calls, resumption, and latency metrics.
5. **Frontend.** Next.js 15: login, an employee voice page, a manager page, and a split-screen demo page.
6. **Grounding.** A Vertex AI Search datastore, with the HRMS policy API as fallback.
7. **Observability and security.** structlog JSON logs, redaction, metrics, rate limits, signed session cookies and WS tickets.
8. **Deploy.** `setup_gcp.sh`, plus the backend and frontend Cloud Run scripts (asia-south1, min-instances 1, session affinity).
9. **Docs.** ARCHITECTURE, DEMO_SCRIPT, UNIT_ECONOMICS, SECURITY, README.

## Needed from the owner (we use MOCK mode until these arrive)

- GCP project ID (and billing on the $100 credit)
- Staging demo credentials for 1 employee and 1 manager, plus the tenant slug
- Whether a Vertex AI Search / Gemini Enterprise datastore over the HR policy documents exists, and its ID
