# Unit economics

All prices are list prices in USD for `asia-south1` (Mumbai), checked on 3 December 2026. INR figures use **₹88 = $1**, which is an assumption, so swap in the current rate.

## Price inputs

| Item | Price |
|---|---|
| Gemini 3.8 Live (Vertex AI): text input | $0.75 / 1M tokens |
| Gemini 3.8 Live: audio input | $3.00 / 1M tokens (audio is 25 tokens per second) |
| Gemini 3.8 Live: text output | $4.50 / 1M tokens |
| Gemini 3.8 Live: audio output | $12.00 / 1M tokens |
| Live billing rule | Each turn is billed for the **whole session context so far**. Context compression (sliding window, trigger 32k tokens) caps this on long calls. |
| Cloud Run (request-based billing, Tier 1) | $0.000024 / vCPU-s and $0.0000025 / GiB-s while serving. An idle min instance costs $0.0000025 / vCPU-s. Requests cost $0.40 / 1M. |
| Vertex AI Search, Enterprise edition + LLM add-on | $4 + $4 per 1,000 queries, as an upper bound with the add-on enabled (10,000 free trial queries per month at the start) |
| Secret Manager | about $0.06 per secret version per month |
| Artifact Registry | $0.10 / GiB-month (0.5 GiB free) |

## Measured token usage

These numbers come from `/metrics/summary`, which sums Gemini's own `usage_metadata`. Each run was a real Gemini 3.8 Live session in asia-south1, against the mock HRMS, with typed user turns and spoken replies:

| Session | Duration | User turns | Prompt tokens | Response tokens | Audio out |
|---|---|---|---|---|---|
| Priya: request leave → read-back → "avunu" → filed | 29 s | 2 | 9,032 | 438 | 12.4 s |
| Priya: duplicate request → explained → follow-up | 24 s | 2 | 7,126 | 521 | 16.5 s |

The fixed prefix (system instruction plus 14 tool declarations) is roughly 2.2k tokens, and every turn re-reads it.

## Cost per conversation

A typical **spoken** leave request takes about 60 s and 4 model turns, including one tool round. Spoken input adds audio tokens for everything the mic streams: Gemini's VAD needs the full stream, so silence is billed too. Later turns re-read earlier audio.

| Component | Tokens | Cost |
|---|---|---|
| Text input (instructions, tools, tool results, transcripts, re-read per turn) | ~9,000 | $0.0068 |
| Audio input (60 s streamed = 1,500 tokens, re-read on average 2.5×) | ~3,750 | $0.0113 |
| Audio output (~25 s of speech) | ~625 | $0.0075 |
| Text output (function calls, transcription) | ~200 | $0.0009 |
| **Gemini total** | | **≈ $0.026 (₹2.3)** |
| Vertex AI Search (1 in 5 calls asks a policy question) | | $0.0016 |
| Cloud Run CPU and memory while the call is active (shared across concurrent calls) | | ≤ $0.0016 |
| **All-in per conversation** | | **≈ $0.03 (₹2.6)** |

The worst case is a 15-minute session (our hard cap) left open with the mic on. Its streamed audio and context growth reach the 32k compression trigger, which makes it roughly **$0.40–0.60**. Per-user WebSocket rate limits, the 15-minute cap and the UI's Stop button keep this rare.

## Fixed monthly cost (demo setup)

| Item | Monthly |
|---|---|
| Backend: 1 min instance (1 vCPU, 1 GiB) idle at request-based rates, about 2.63M s | ≈ $13 |
| Frontend: scales to zero (pays only while serving pages) | < $1 |
| Secret Manager (2 secrets), Artifact Registry (about 0.6 GiB), Cloud Build (inside the free tier) | < $0.50 |
| Vertex AI Search index storage (3 small HTML documents) | ≈ $0 |
| **Total** | **≈ $14** |

**Within the $100 credit**: about $14 of baseline for December, plus about 300 test and demo conversations ($9), comes to roughly **$25**. After judging, set `MIN_INSTANCES=0` on the backend, or delete both services. We deliberately chose request-based billing over `--no-cpu-throttling`: always-on CPU would cost about $52 a month for one instance. An open WebSocket counts as an active request, so CPU is still allocated for the whole call.

## ROI sketch: 1,000-worker plant

Assumptions: 1.5 leave or attendance interactions per worker per month. Today each one takes about 5 minutes of an HR desk or supervisor's time, at ₹300 per hour loaded cost. Workers also lose time queueing at the HR desk, which we don't count here.

| | Per month |
|---|---|
| Interactions | 1,500 |
| Current cost: 1,500 × 5 min = 125 h × ₹300 | **₹37,500** |
| VoiceHR: 1,500 × ₹2.6 + ₹1,250 fixed | **≈ ₹5,150** |
| Saving | ≈ ₹32,000 per month (≈ 86%) |

The larger, less measurable win is *access*. Shift workers who never use the web HRMS (low literacy, Telugu or Hindi only, gloves on) can file, check and get decisions on their own in under a minute. The manager approves by voice in about 20 seconds, and each step is audited.

## Cost levers if usage grows

- Shorter tool descriptions and a tighter system prompt. The ~2.2k-token prefix is re-read every turn.
- Lower the compression trigger, for example 16k → 8k, for long sessions.
- End the session after 30 s of silence, from the client side.
- We already use extractive mode, where Gemini phrases the answer from the passages. If you don't need extractive answers, Standard edition ($1.50 per 1k, snippets only) is cheaper still.
