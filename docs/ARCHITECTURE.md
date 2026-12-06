# Architecture

Ziantrix VoiceHR is a separate service. It shares no code with the Ziantrix HRMS and reaches it only through the HRMS public HTTP API, using the logged-in employee's own JWT.

```mermaid
flowchart LR
  subgraph Browser
    MIC[Mic AudioWorklet<br/>48k → 16k PCM16, 20 ms] --> WS
    WS[WebSocket client] --> SPK[Playback AudioWorklet<br/>24k PCM16, jitter buffer]
    UI[Next.js UI<br/>transcript · timeline · confirm card]
  end
  subgraph CloudRun[Cloud Run · asia-south1 · voicehr-backend]
    GW[/ws/voice gateway<br/>origin check · single-use ticket/]
    BR[LiveVoiceBridge<br/>reconnect · barge-in · latency]
    CS[ConversationSession<br/>TurnTracker · PendingActionStore]
    TX[ToolExecutor<br/>role checks · rate limit · audit]
    VAL[Deterministic core<br/>dates · language · leave validation]
  end
  WS <-->|PCM16 + JSON events| GW --> BR
  BR <-->|native audio in/out, function calls| GEM[Gemini 3.8 Live<br/>Vertex AI · asia-south1]
  BR --> CS --> TX --> VAL
  TX -->|employee JWT| HRMS[(Ziantrix HRMS API)]
  TX -->|get_leave_policy| VAIS[(Vertex AI Search<br/>HR policy datastore)]
  TX -.fallback.-> HRMS
  UI -->|REST via Next rewrites| API[FastAPI REST<br/>login · ticket · lists · metrics]
  API --> HRMS
```

## Model and region

| Choice | Why |
|---|---|
| `gemini-3.8-live` on Vertex AI | GA since 24 Sep 2026. It takes native audio in and gives native audio out in one model, so there is no separate STT or TTS step. `gemini-live-2.5-flash-native-audio` retires 13 Dec 2026, so it is only a config fallback (`GEMINI_LIVE_MODEL`). |
| `asia-south1` (Mumbai) for the model **and** Cloud Run | The users are in India. The 3.8 Live model is not on the `global` endpoint. Keeping the backend and the model in the same region removes a cross-region hop from each audio round trip. |
| Voice `Kore` | Clear in English, Hindi and Telugu. Change it with `GEMINI_VOICE`. |
| Vertex AI auth by ADC | Locally, `gcloud auth application-default login`. On Cloud Run, the `voicehr-runtime` service account with `roles/aiplatform.user`. The code has no API keys. |

### ADK or google-genai

We use **google-genai 3.6.1 directly** (`client.aio.live.connect`), not ADK. We checked ADK first, as the brief asked:

- ADK 2.15.1 pins `google-genai<3`, but the 3.8 Live model's config (`explicit_vad_signal`, 3.x context compression types) needs genai 3.x. The two do not install together.
- ADK issue #8258 is still open: resumed Live sessions can close with WebSocket code 1008. Session resumption is how we survive the roughly 10-minute connection limit, so this bug hits our core path.

ADK's main gains are its runner and its tool plumbing. Our tools need server-side transaction control, such as the two-phase confirmation that has to see user turns. With ADK we would have had to build that around the runner anyway. The `LiveVoiceBridge` is under 400 lines and is covered by tests that use a fake Live session.

## Live session configuration

`app/agent/live.py: build_live_config`

| Setting | Value | Reason |
|---|---|---|
| `response_modalities` | `AUDIO` | Native audio out |
| `input_audio_transcription`, `output_audio_transcription` | on | Transcript UI, language badge, confirmation classification, audit |
| `realtime_input_config.automatic_activity_detection` | start HIGH, end LOW, prefix 200 ms, silence 500 ms | HIGH start catches soft speech: the browser's noise suppression and echo cancellation already remove hum and the agent's own voice (measured on a laptop: the agent's speech reaches the server as near-silence). 500 ms of silence, the low end of Google's 500–800 ms guidance, keeps the wait after the user stops talking short (it is most of the gap between server and browser-measured latency); raise `VAD_SILENCE_DURATION_MS` toward 700 if people who pause mid-sentence get cut off. Set `VAD_START_SENSITIVITY=LOW` for very loud venues. |
| `activity_handling` | `START_OF_ACTIVITY_INTERRUPTS` | Barge-in. The server sends `interrupted`, and the browser flushes the playback buffer right away. |
| `explicit_vad_signal` | on | Gemini's own end-of-speech marker, when sent, is used as the start time for latency measurement. |
| `session_resumption` | handle kept per session | Transparent reconnect on `go_away` and on drops (up to 5 attempts). If the handle fails, a fresh session is started with a summary of the conversation so far. |
| `context_window_compression` | sliding window, trigger 32k, target 16k | Long sessions stay cheap and inside the window. |
| Tools | function declarations, `behavior=BLOCKING` | Manager-only tools are left out for employees. |
| Not sent on 3.8 | `enable_affective_dialog`, `proactivity` | 3.8 rejects them. They are sent only when a 2.5 model is configured. |

`go_away` is deferred until the model is idle, so we never cut off a sentence. `session.receive()` ends after each `turn_complete`, so the bridge loops around it.

## Audio pipeline

- **Capture**: `public/worklets/capture-worklet.js`. A one-pole low-pass filter, then linear resampling from the device rate to 16 kHz, then 20 ms PCM16 frames (640 bytes) sent as binary WebSocket messages. `echoCancellation`, `noiseSuppression` and `autoGainControl` are requested from the browser.
- **Playback**: `public/worklets/playback-worklet.js`. A 24 kHz PCM16 queue with 80 ms of prebuffer to absorb network jitter. On `interrupted` the queue is flushed, so the agent stops within one render quantum.
- **No mic**: if the mic is denied or missing, the session continues in typed-only mode, and replies are still spoken.
- **Start-up order**: the playback context is created in the click (autoplay policy). The session is dialled while the mic opens (3–4 s on some Windows laptops), and the greeting is held until the mic is live, so the user cannot answer into a closed mic.
- **Latency**: the backend measures time-to-first-audio (TTFA) from the best end-of-speech estimate to the first model audio chunk. In order of preference, that estimate is Gemini's VAD end signal, the typed-send time, and otherwise the earlier of the last voiced frame (adaptive RMS gate) and the last input transcript. Each turn's TTFA is pushed to the UI and summarized at `/metrics/summary` (p50 and p95).

## Real-time robustness

One asyncio loop carries every live conversation, and audio is real time, so the rule is: nothing waits on anything slower than itself, every buffer is bounded, and stale audio is dropped rather than delivered late. Sources are the Gemini Live best-practice and troubleshooting pages, the Python asyncio developer guide, the websockets backpressure guide, the Chrome AudioWorklet design notes and the Cloud Run container contract.

| Concern | What we do | Where |
|---|---|---|
| Blocking the event loop | Google credentials are loaded once, in a worker thread, at startup, and shared by Gemini and Vertex AI Search. Left alone, each client ran `google.auth.default()`, which runs the gcloud CLI (5–40 s on Windows), and the Discovery Engine client did it synchronously, freezing all voice streams. A watchdog measures loop lag every 250 ms, logs `event_loop.stalled` above 100 ms and reports `event_loop` in `/metrics/summary`. | `app/core/gcp_auth.py`, `app/observability/loop_monitor.py` |
| Mic audio to Gemini | The WebSocket reader never awaits Gemini. Frames go to a 500 ms bounded queue with a per-connection sender task; on backlog the oldest frames are dropped (`audio_frames_dropped`). Frames are 20 ms (Google: 20–40 ms). | `LiveVoiceBridge.send_audio` |
| Server to browser | One writer task with an ordered, bounded queue. Callers never block, so a slow tab cannot stall reading from Gemini; a client that stops reading overflows the queue and its session ends (`client_not_reading`), as the websockets docs recommend. | `app/ws/voice_gateway.py: Outbound` |
| Browser to server | Mic frames are dropped while more than about 1 s is waiting in the socket (`bufferedAmount`). | `lib/ws.ts` |
| Audio thread | The capture worklet allocates nothing per render quantum (no GC pauses on the audio thread). | `capture-worklet.js` |
| Echo | `echoCancellation: "all"` (cancel everything the browser plays, Chromium 141+), falling back to `true`; if the browser reports it off, the UI asks for headphones. | `lib/audio/engine.ts` |
| Devices | A mic track that ends (unplugged, driver reset) is re-opened once; a suspended context is resumed; a playback context that reports `error` is rebuilt on the new default output. | `lib/audio/engine.ts`, `lib/ws.ts` |
| Deploys | Uvicorn gets SIGTERM as PID 1 (`exec`), closes sockets with 1012 and has 8 s (`--timeout-graceful-shutdown`) before Cloud Run's SIGKILL at 10 s. The browser reconnects once, silently, on 1012/1001. | `Dockerfile`, `main.py`, `lib/ws.ts` |
| WebSocket settings | Per-message deflate off (PCM barely compresses), 1 MB max message (frames are 640 B). | `Dockerfile`, `main.py` |
| Interruptions | Gemini keeps in its history whatever was sent to the client, played or not, and has no truncate call. So the server forwards audio immediately (no server-side output queue in normal operation) and the browser's prebuffer stays at 80 ms. | `live.py`, `playback-worklet.js` |

**Regression test**: `tests/voice.live.spec.ts` drives the real UI, the real browser audio pipeline and real Gemini with a recorded question played through Chromium's fake mic (`VOICE_E2E=1 npx playwright test voice`). It asserts the question is heard, the tool runs, time to first audio is under 1.5 s, and nothing was flushed (cut off).

**Not done yet**: transparent resumption with client-message replay, and a load test sized to the project's Live API session quota.

## Write safety: two-phase confirmation

The model can **prepare** a write. It can never perform one directly. Every write goes through `PendingActionStore` (`app/agent/confirmation.py`):

```mermaid
stateDiagram-v2
  [*] --> AWAITING: prepare_* (validated, read-back text built server-side)
  AWAITING --> AWAITING: new prepare_* supersedes old
  AWAITING --> EXECUTING: confirm_pending_action + authorized
  AWAITING --> CANCELLED: cancel_pending_action / user says no / correction
  AWAITING --> EXPIRED: 90 s TTL
  EXECUTING --> DONE: HRMS 2xx
  EXECUTING --> AWAITING: retryable HRMS failure (same idempotency key)
  EXECUTING --> FAILED: non-retryable HRMS error
  DONE --> [*]
```

`confirm_pending_action` is authorized only if **all** of these hold. They are checked server-side from the `TurnTracker`, not from anything the model says:

1. The action belongs to this session and this user. An unknown or made-up id falls back to the single awaiting action.
2. It has not expired (TTL 90 s) and has not already run.
3. The read-back was **delivered**: the model turn that carried it completed, or was interrupted after at least 3 s of audio.
4. A **user turn arrived after** that delivery, and that turn has not already authorized another attempt (`consumed_user_seq`). One "yes" equals one execution.
5. That user turn's text classifies as **AFFIRM**, or it was a tap on the Confirm button. The classifier covers English, Hindi, Telugu and mixed speech ("haan", "avunu", "theek hai", "cheyyi", "go ahead"), in all three scripts: Gemini writes code-mixed speech in the script of the main language, so a Telugu speaker's "yes, continue" arrives as "ఎస్, కొనసాగించండి" and a Hindi speaker's "okay" as "ओके". Phrases match whole words only. Negation wins over affirmation, including Telugu negative suffixes (చేయొద్దు, చేయకండి, cheyyoddu). A negation that carries a new date or leave type is a **CORRECTION**: the action is cancelled and the model is told to prepare again. "Yes, but ..." with a new date or leave type is also a correction; without one it is unclear. After an unclear reply the agent asks once, briefly, and points to the Confirm button. If the transcript lags, the server waits up to 0.8 s for it. Transcript fragments that arrive within 1.5 s of each other are joined into the same user turn.

**Reply classifier** (`agent/reply_classifier.py`). The word rules cannot know every phrasing. When they return unclear, a separate Gemini 3.5 Flash-Lite call (asia-south1) classifies the reply:

- **Inputs:** a fixed instruction, a summary of the action with names and reasons removed, and the reply (at most 200 characters).
- **Output:** JSON constrained by a schema to yes / no / change / unclear, with temperature 0 and minimal thinking.
- **Prefetch:** it starts as soon as the transcript is final, so the result is usually ready before Gemini Live calls `confirm_pending_action`.
- **Latency:** a hedged second request goes out after 1 s; the total budget is 2.5 s; a circuit breaker opens after 3 failures.
- **Failure mode:** every failure is "unclear", so the agent asks again in one sentence and points to the Confirm button.
- **Accountability:** who judged the yes (`rules`, `model` or `tap`) goes to the audit record, the `confirm.classify` span and `/metrics/summary`.
- **Release gate:** `scripts/eval_confirmation.py` on `tests/fixtures/confirmation_eval.jsonl` (130 labelled replies across three languages and three scripts) must show zero false yeses and at least 95% yes recall. Measured: 99.2% accuracy, 100% yes recall, p50 528 ms.

Each write carries a per-action idempotency key (`Idempotency-Key` header), `source="voice_agent"` and `notes="Filed via Ziantrix VoiceHR"`. Every step is appended to the audit log. `undo_last_action` withdraws the last leave request filed in this session, if the HRMS supports cancellation. Nobody can approve their own leave: this is enforced in validation and again by the HRMS.

## Deterministic core vs the model

Gemini does the listening, reasoning, language mirroring, tool selection and speaking. Anything that must be *right* is deterministic and unit-tested:

- `agent/dates.py`: "repu", "kal", "parso", "agle somvaar", "next Friday", "15 tareekh", ISO and dd/mm dates. Dates resolve in IST. "kal" and "next <weekday>" inside the same week are flagged ambiguous, and the model asks which day is meant.
- `agent/validation.py`: leave type matching (with aliases), balances, half days, weekly offs, holidays, blackout periods (with the next free working day suggested), probation eligibility, duplicate and overlapping requests, and backdating (sick leave only, up to 3 days). Results are `ok`, `needs_clarification` or `out_of_policy`, each with a reason code and the alternatives to offer.
- `agent/language.py`: script and romanized-marker language detection (te, hi, en, te-en, hi-en) and confirmation classification.

Tool results include a short `say` hint, so replies stay short and never invent numbers.

## Policy grounding

`get_leave_policy` is a normal function tool. On Vertex AI, the Live API cannot combine built-in search grounding with function declarations, so search runs as our own tool:

1. **Vertex AI Search** (Discovery Engine `SearchService`, engine `voicehr-policy-search`, Enterprise tier with the LLM add-on) over `docs/policies/*.html`.
   - The default mode is `VERTEX_SEARCH_MODE=extractive`. It returns extractive answers and one trimmed segment from the top 2 documents, with citations, in about 0.4–0.8 s, and Gemini Live phrases the spoken answer from those passages.
   - `summary` mode asks Search for its own Gemini summary instead. We measured 3–5 s extra per voice turn in this mode (grounded TTFA rose from about 1.8 s to about 5.7 s), so it is off by default.
   - The search runs concurrently with the HRMS policy reads, under a 6 s timeout.
2. **Fallback**: the HRMS policy API (weekly offs, blackouts, backdating rules) plus holidays, turned into a citable fact list. This is used when no serving config is set, when search fails, or when search finds nothing.

`infra/setup_policy_search.sh` creates the bucket, datastore, import and engine. `scripts/probe_policy_search.py` smoke-tests them.

## HRMS integration

- `hrms/protocol.py` defines `HRMSClient`. `HttpHRMSClient` (real) and `FakeHRMS` (`MOCK_HRMS=true`) both implement it, and the integration tests run against the fake.
- Login is `POST /auth/token`, form-encoded. The token pair is held in the server-side `AuthSession` and refreshed shortly before it expires. The browser only gets an HMAC-signed, HttpOnly session cookie.
- Errors are RFC 7807 problem+json and map onto a typed `HRMSError` hierarchy. Reads retry on 5xx and timeouts. Writes retry only when the connection was never made, and always reuse the same idempotency key.
- The response models are tolerant (`extra="allow"`, camelCase and snake_case aliases), because the OpenAPI spec needs auth. `scripts/sync_openapi.py` fetches the spec once credentials exist, and `tests/test_contract_openapi.py` then checks our models against it.
- HRMS already notifies approvers, so VoiceHR does not send notifications of its own. It shows a "Manager notified by HRMS" step in the timeline.

## Scaling and state

Voice sessions, pending actions, WS tickets, rate-limit buckets and metrics are held **in memory** in one process. That is the right trade-off for a demo running on a $100 credit, and it keeps the confirmation state machine free of distributed race conditions. Production would add:

- **Redis (Memorystore)** for session, pending-action and ticket stores. The store interfaces are already narrow.
- Cloud Run session affinity is already on, so a WebSocket and its REST calls land on the same instance.
- The audit log goes to Cloud Logging today. It would also go to BigQuery or the HRMS audit API for retention.

The backend runs as one Uvicorn worker with up to 40 concurrent requests (each live call is one WebSocket), min 1 and max 1 instance, and a 60-minute request timeout. The frontend is a stateless Next.js standalone server that scales to zero.

## Frontend

Next.js 15 (App Router), React 18.3, TypeScript 5.9, Tailwind 3, Zustand. REST calls go through Next rewrites to the backend, so they are same-origin and the cookie stays first-party. The WebSocket connects directly to the backend URL from `/api/config`, authenticated by a 30-second single-use ticket. Each voice panel has its own Zustand store, so the split-screen demo page can run employee and manager sessions side by side, each in its own cookie slot.

## Observability

- structlog JSON logs with a `severity` field for Cloud Logging. A redaction processor scrubs JWTs, bearer tokens, emails, phone numbers, passwords and known names. Users appear only as an HMAC hash (`user_hash`). Raw audio is never logged.
- `GET /healthz` (liveness), `GET /readyz` (HRMS reachability, cached 30 s, 503 when degraded), `GET /metrics/summary`: sessions, TTFA p50 and p95 (server and browser-measured), tool calls, successful writes, clarifications, out-of-policy refusals, escalations, barge-ins, token usage, dropped mic frames and event-loop lag.

### Traces (OpenTelemetry)

`app/observability/tracing.py`. One trace per conversation, in the conversation → turn → step shape LiveKit and Pipecat use:

```
voice.session            role, model, region, end reason, turns, tool calls, p50 latencies, dropped frames
├─ live.connect          each (re)connect to Gemini Live: attempt, resumed, error
├─ voice.turn            kind (greeting | speech | text | tap), seq, language, outcome (completed | superseded |
│  │                     session_closed), voice.ttfa_ms, voice.client_ttfa_ms, with_tools, interrupted, audio_out_ms
│  │                     events: user_speech_end (server VAD), first_audio, interrupted
│  ├─ tool.<name>        status, reason codes; ERROR status on failures
│  │  └─ policy.search   mode, outcome (hit | miss), citations, error
│  └─ voice.heard        the wait the user perceived, as a bar ending when the answer became audible
```

`TRACE_EXPORTER=gcp` (set by `infra/deploy_backend.sh`) exports to Cloud Trace through a batch processor, so exporting never sits on the audio path; spans are flushed on shutdown. `console` prints spans locally; `none` (default) installs nothing. Spans carry no transcripts, names, employee IDs or tokens: users appear only as the salted hash used in logs. Cloud Trace needs `roles/cloudtrace.agent` on the runtime service account (`infra/setup_gcp.sh`).

### Latency measured in the browser

Server TTFA cannot see the network back to the user, the playback prebuffer or the output device. `lib/latency.ts` measures what the user waits: from the last voiced mic level frame (about 50 ms resolution, after the browser's noise suppression; a typed or tapped turn counts from the send) to the moment the playback worklet starts the answer, plus the context's `outputLatency`. Greetings and resumes after a jitter underrun are not counted; while the agent is audible only a sustained voice counts, so echo leaking through cannot start a measurement. The browser sends `{"type":"client_latency","ms":...}`; the server records it in metrics and on the turn's span. The UI badge shows this number ("until you heard it"), with the server TTFA in its tooltip.
