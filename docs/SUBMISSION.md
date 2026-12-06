# Submission pack: Build with Gemini (Hack2skill × Google Cloud × YourStory)

Problem Statement 02: **Voice-Driven Agentic Workflow Automation**. The brief targets manual, multi-step business processes, such as logging a field visit or filing a claim. VoiceHR turns the most frequent of these for frontline staff (leave, attendance and approvals) into one spoken sentence and a "yes", in Telugu, Hindi, English or a mix.

## Where the judges will find each criterion

| Criterion (weight) | Evidence | Where |
|---|---|---|
| **Gemini Enterprise capability (25%)**: depth, correctness, agentic design | Gemini 3.8 Live on Gemini Enterprise Agent Platform (Vertex AI) in asia-south1, with native audio in and out and no separate speech-to-text or text-to-speech step. 14 function tools (12 for employees, plus 2 for managers) across a multi-step agent loop: check the balance, then validate, prepare, read back, confirm and write. Vertex AI Search grounding with citations. A second Gemini (3.5 Flash-Lite) acts as an isolated confirmation checker, using structured output, hedged requests and a circuit breaker. Plus barge-in, go-away reconnects, context compression and server VAD tuning. | [ARCHITECTURE.md](ARCHITECTURE.md), `backend/app/agent/` |
| **Product quality & execution (25%)** | 272 backend tests plus browser end-to-end tests, including a live spoken-audio test that runs against Gemini. Server time to first audio is 0.45–0.6 s; the user hears the answer about 1.5 s after they stop speaking, measured in the browser. OpenTelemetry trace per turn. Server-enforced two-phase writes with idempotency keys. Deployed on Cloud Run. | `backend/tests`, `frontend/tests`, `/demo` metrics bar |
| **Use case & business impact (20%)** | India's frontline workforce has phones but no time for forms. A leave request drops from a multi-screen app flow to about 20 seconds of speech. Cost is about ₹2.6 per conversation, all-in. Every write runs under the employee's own HRMS login and leaves an audit trail, so HR can adopt it without new risk. | [UNIT_ECONOMICS.md](UNIT_ECONOMICS.md), [SECURITY.md](SECURITY.md) |
| **Innovation & presentation (20%)** | Code-switched Tenglish and Hinglish both ways. Interrupting mid-read-back corrects the request. The manager approves by voice, and the employee hears the result live. A "yes" detector that understands "ఎస్, కొనసాగించండి" and never turns a "no" into a yes (99.2% accuracy on 130 replies, zero false yeses). Privacy by design for the DPDP Act and GDPR. | Video, [PRIVACY.md](PRIVACY.md) |
| **User generated content (10%)** | The LinkedIn posts below, tagging Google Cloud, YourStory and Hack2skill, with #BuildwithGemini | Your LinkedIn |

## Demo video script (1 min 50 s)

Record `/demo` in Chrome with a headset. Play low factory ambience from a second device (see [DEMO_SCRIPT.md](DEMO_SCRIPT.md)). Keep the metrics bar and the action timeline visible.

| Time | On screen | Voice-over or speech |
|---|---|---|
| 0:00–0:10 | Title card, then the `/demo` split screen | VO: "Most of India's workforce doesn't sit at a desk. Filing leave still means forms. This is VoiceHR, built on Gemini Enterprise." |
| 0:10–0:30 | Priya taps the mic. The privacy notice appears in Telugu; tap Start. Gemini greets her. | Priya: **"Naaku repu casual leave kavali."** Point at the timeline: balance check, then prepare. |
| 0:30–0:45 | The read-back starts in Tenglish | Priya interrupts mid-sentence: **"Kaadu, Monday ki marchandi."** The audio stops and the corrected read-back plays. |
| 0:45–0:55 | Read-back for Monday | Priya: **"ఎస్, కొనసాగించండి."** Timeline: user confirmed, written to HRMS, manager notified. |
| 0:55–1:20 | Right panel: Anil | Anil: **"Pending approvals kya hain?"**, then **"Priya ki leave approve karo"**, then **"Haan, kar do."** On the left, Priya's request turns *approved* and she hears it. |
| 1:20–1:35 | Ravi, or the policy alternate | **"Mujhe kal se do din ki leave chahiye"**: the agent explains the low balance and offers alternatives. Nothing is written. |
| 1:35–1:50 | Metrics bar, then the architecture diagram | VO: "Native audio with Gemini 3.8 Live, grounded on Vertex AI Search, and every write confirmed and audited under the employee's own login. Around ₹2.6 a conversation." |

Before recording, do a dry run, and reset the mock HRMS by restarting the backend.

## LinkedIn posts

**Post 1: build journey** (publish today)

> Most of India's workforce doesn't sit at a desk. For a machine operator or a site supervisor, "apply for leave" still means a form, an app they never open, or a call to HR.
>
> For #BuildwithGemini I built **VoiceHR**: say "Naaku repu casual leave kavali" in Telugu, Hindi, English, or the mix we actually speak, and it's filed in the HR system under your own login after you hear it read back and say yes. Managers approve by voice the same way.
>
> What I learned building on Gemini Enterprise:
> 🔹 Gemini 3.8 Live's native audio means no speech-to-text → LLM → text-to-speech chain. Around 0.5 s server latency, and users can interrupt mid-sentence.
> 🔹 People say "yes" in a hundred ways: ఎస్, అవును, "haan ji, aage badhiye". The AI never decides alone. Fixed rules go first, a separate Gemini Flash-Lite check handles the rest, and a "no" always wins.
> 🔹 Agentic doesn't mean unchecked. Every write is a two-step read-back and confirm, enforced in code with an audit trail.
> 🔹 Privacy by design: no audio stored, no emotion inference, data kept in the Mumbai region.
>
> Thanks @Google Cloud, @YourStory and @Hack2skill for the push to build something real.
>
> #BuildwithGemini #GeminiEnterprise #VoiceAI #GoogleCloud #HRTech #Telugu #Hindi

Attach a 30–45 s clip: the Telugu request, the barge-in correction and the confirmation.

**Post 2: results** (after submission, or on demo day)

> Shipped. VoiceHR: voice-first HR for frontline teams on Gemini Enterprise.
> 📊 ~1.5 s from when you stop speaking to when you hear the answer · 99.2% accurate yes/no understanding in 3 languages and scripts, with zero false yeses · ~₹2.6 per conversation
> A 2-minute demo is below. What other frontline workflow should become a sentence?
> #BuildwithGemini @Google Cloud @YourStory @Hack2skill

Reply to every comment on the first day: the rubric scores reach and engagement.

## Submission checklist

- [ ] Public demo URL works without a Google login. It is blocked today by the org's domain-restricted sharing policy (see README, "Public access"). An org admin must allow `allUsers` on the two Cloud Run services, or the judges get a 403.
- [ ] Cloud Run redeployed with the latest code (`infra/deploy_backend.sh`, then `infra/deploy_frontend.sh`), after `infra/setup_gcp.sh`.
- [ ] Demo video, 1–2 minutes, uploaded and unlisted, with the link in the form
- [ ] LinkedIn post 1 is live, with tags and #BuildwithGemini
- [ ] Repository link, README opens with the problem, the demo and the architecture
- [ ] Smoke check of the deployed URL from a phone on mobile data: mic permission, greeting, one leave request
