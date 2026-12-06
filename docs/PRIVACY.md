# Privacy and compliance

This is VoiceHR's record of processing and the evidence for its privacy controls. It covers India's DPDP Act 2023 with the DPDP Rules 2025, the EU GDPR (in case EU-based employees use the service), and the EU AI Act. It is written for the people who must sign off a pilot: the employer's DPO or grievance officer, security reviewers and legal counsel.

> **Status.** The controls below are built and tested. Compliance itself is a legal judgement, and it also depends on contracts and decisions that sit outside the code ([Open items](#open-items-outside-the-code)). Nothing here is legal advice.

## Roles

| Party | DPDP Act | GDPR |
|---|---|---|
| The employer (the tenant) | Data Fiduciary | Controller |
| Ziantrix (VoiceHR operator) | Data Processor, acting under a contract with the employer (s.8(2)) | Processor (Art. 28) |
| Google Cloud (Vertex AI, Cloud Run, Logging, Trace, Secret Manager) | Sub-processor | Sub-processor, under the Cloud Data Processing Addendum |
| The employee | Data Principal | Data subject |

The employee's HR record stays in the employer's HRMS. VoiceHR never copies it into its own store, and it acts in the HRMS only with the employee's own login (see [SECURITY.md](SECURITY.md)).

## Lawful basis

- **DPDP Act:** s.7(i), "for the purposes of employment". Leave, attendance and approvals are employment purposes, so consent is not the basis. A notice is still shown, as good practice and for transparency (s.5 strictly applies only to consent-based processing).
- **GDPR:**
  - Art. 6(1)(b): the employment contract (leave, attendance).
  - Art. 6(1)(c): statutory leave and attendance records.
  - Art. 6(1)(f): security and the audit trail.
  - Consent is not used, because an employee cannot freely refuse their employer (EDPB Guidelines 05/2020).
  - A sick-leave reason can be health data (Art. 9). VoiceHR minimises it: the assistant never asks for one, and it records only a neutral word if the user wants a reason (Art. 9(2)(b) if any is recorded).

## Records of processing (GDPR Art. 30)

| Activity | Data | Purpose | Recipients | Retention |
|---|---|---|---|---|
| Voice conversation | Microphone audio, transcripts, replies | Understand and answer the employee | Google Vertex AI (Gemini Live), in the `asia-south1` endpoint | Audio is never stored by VoiceHR. Transcripts stay in server memory for the session only. |
| Yes/no check before a write | Reply text (at most 200 characters) and a summary of the action with names and reasons removed | Make sure nothing is submitted without a clear yes | Google Vertex AI (Gemini 3.5 Flash-Lite), `asia-south1` | Not stored by VoiceHR |
| HR actions | Leave dates and type, check-in time and location if shared, approval decisions | Carry out the employee's request | The employer's HRMS | The employer's HRMS policy |
| Policy questions | The question text | Answer from company policy | Vertex AI Search (location `global`) or the HRMS policy API | Not stored by VoiceHR |
| Audit trail | Pseudonymous user ID (salted HMAC), action kind, status, time, HRMS reference, who judged the yes (`rules`, `model` or `tap`) | Proof of what was done on the employee's behalf; security | Cloud Logging, regional bucket | 400 days (configurable, at least 365) |
| Operations | Latency, counts, traces with no transcripts or names | Reliability | Cloud Trace, in-memory metrics | Traces 30 days. Metrics in memory. |
| Login session | Employee profile and HRMS tokens (server-side only) | Act as the employee | None | Until logout, or 8 hours |

## Data minimisation (DPDP s.8, GDPR Art. 5(1)(c), Art. 25)

| Control | Where it is implemented |
|---|---|
| No audio is written to disk or logs; only durations are counted | `ws/voice_gateway.py`, `agent/live.py` |
| Logs carry no transcripts. A redactor removes tokens, emails, phone numbers and known names, and users appear only as a salted hash. | `security/redact.py`, `observability/logging.py` |
| The yes/no check receives no name, employee ID, hash, tenant or session ID. Colleague names and free-text reasons are replaced before sending. | `agent/reply_classifier.py`, `minimise_summary`, `tests/test_reply_classifier.py` |
| The assistant never asks for medical or other sensitive details, and keeps them out of tool arguments | `agent/prompts.py` (PRIVACY section), tool schemas |
| Live session resumption is off by default. With it on, Google keeps session audio for up to 24 hours. Reconnects use a short summary that VoiceHR keeps in memory instead. | `LIVE_SESSION_RESUMPTION=false`, `tests/test_live_bridge.py` |
| Vertex AI prompt caching is turned off, because the default `DURABLE` mode keeps derived prompt data at rest for up to 24 hours | `infra/setup_gcp.sh` (PATCH `cacheConfig` with `disableCache: true`) |
| No voiceprints and no speaker identification, so voice is not biometric data (EDPB Guidelines 02/2021, para 81) | By design |
| No emotion inference. `enable_affective_dialog` is explicitly `False`. | `agent/live.py`, `tests/test_redact_tools_schema.py` |
| The browser stores only the acknowledged notice version, never transcripts or personal data | `components/PrivacyNotice.tsx` |

## Transparency

- **Notice before the microphone opens** (`components/PrivacyNotice.tsx`):
  - It appears on first use and again whenever `PRIVACY_NOTICE_VERSION` changes.
  - It is in English, Hindi and Telugu, and opens in the user's preferred language. DPDP s.5(3) allows notices in English or an Eighth Schedule language.
  - It says the service is AI, where the audio goes, that nothing is recorded or used for training, and that nothing is submitted without a yes.
  - If the notice version cannot be loaded, the notice is shown anyway.
- **AI disclosure (EU AI Act Art. 50(1)):** the greeting says it is "VoiceHR's AI assistant", and the assistant confirms it is an AI if asked. Art. 50 has applied since 2 Aug 2026.
- **Full notice at `/privacy`:** what is used, why and for how long (served from `app/privacy.py` so the page, the export and this file match); what is never done; how the automated check works; where data is processed; the user's rights; and the contact (`PRIVACY_CONTACT`, DPDP Rule 9 and GDPR Art. 13(1)(b)).

## Rights

| Right | How it works |
|---|---|
| Access and portability (GDPR Arts. 15, 20; DPDP s.11 where it applies) | `GET /api/privacy/my-data` returns everything VoiceHR holds about the caller as JSON: profile, pseudonymous ID, activity records and the data inventory. The "Download my data" button on `/privacy` calls it. Each request is logged as `privacy.access`. |
| Erasure (GDPR Art. 17; DPDP s.12 where it applies) | `POST /api/privacy/erase-details` removes the readable details (dates, names) from the caller's activity records. The bare trail (kind, status, time, HRMS reference) is kept for its retention period as evidence of what was done on the person's behalf, under GDPR Art. 17(3)(b) and (e) and DPDP Rule 6(1)(e). Transcripts need no erasure because they are never kept after a session. |
| Correction of the HR record | Through HR in the HRMS. VoiceHR keeps no copy of it. |
| Grievance (DPDP s.13; Rule 14(3): within 90 days) | Through the published contact. The employer as fiduciary owns the process. |
| Not being subject to automated decisions (GDPR Art. 22) | See below. |

DPDP ss.11–12 apply to consent-based processing, so they are not strictly triggered by s.7(i) employment processing. VoiceHR offers access and erasure anyway.

## Automated decision-making

VoiceHR makes no HR decisions. Managers approve or reject leave. The only automated step is checking whether the employee's own reply to "Shall I go ahead?" was a yes.

1. Deterministic word rules decide first, and a refusal always wins.
2. If the rules are unsure, an isolated Gemini Flash-Lite call classifies the reply. It has no tools, it cannot see the conversation, its output is constrained to one of four values, and any error or timeout makes it fail closed to "unclear".
3. "Unclear" only means the employee is asked again, or can tap Confirm.

Every write records who judged the yes (`confirmed_by`: `rules`, `model` or `tap`) in the audit trail and in the trace.

The classifier is held to a release gate before every change: **zero false yeses and at least 95% yes recall** on a labelled set of 130 replies in English, Hindi, Telugu and mixed speech, across Latin, Devanagari and Telugu scripts (`tests/fixtures/confirmation_eval.jsonl`, run with `scripts/eval_confirmation.py`).

| Measured 5 Dec 2026 (asia-south1) | |
|---|---|
| Accuracy | 99.2% |
| Yes recall | 100% |
| False yeses | 0 |
| Latency p50 | 528 ms |
| Latency p95 | 1,050 ms |

Our reading is that Art. 22 does not apply: the employee decides, the step has no legal or similarly significant effect on its own, and a misread "no" only re-prompts. Under the broad reading of "decision" in CJEU C-634/21 (SCHUFA), the mitigations above apply in any case: human confirmation, a tap alternative, undo, logging and evaluation.

**EU AI Act.**
- Annex III point 4 covers AI used for decisions in work relationships.
- VoiceHR performs a narrow procedural task (taking requests and checking confirmations), which falls under the Art. 6(3) derogation. That assessment must be documented (Art. 6(4)) and registered (Art. 49(2)) before EU use.
- If a future version recommends approvals, it moves towards high-risk. Annex III obligations apply from 2 Dec 2027 under Reg. (EU) 2026/1744.
- The emotion-recognition prohibition in Art. 5(1)(f) is respected (see minimisation above).

## Where data is processed

| Service | Location | Notes |
|---|---|---|
| Cloud Run, Secret Manager | `asia-south1` (Mumbai) | Secrets use user-managed replication in the region only (`setup_gcp.sh`) |
| Gemini Live (`gemini-3.8-live`) | `asia-south1` endpoint | Google's data-residency table guarantees in-region ML processing outside the US and EU only with **Single Zone Provisioned Throughput**. With pay-as-you-go, the endpoint is regional but processing location is not contractually guaranteed. |
| Gemini 3.5 Flash-Lite (yes/no check) | `asia-south1` | Listed for India in Google's residency table, with the same provisioned-throughput condition |
| Vertex AI Search (policy questions) | `global` | Receives only the question. To avoid this, use the HRMS policy API (leave `VERTEX_SEARCH_SERVING_CONFIG` empty). |
| Cloud Logging | Regional bucket `voicehr-logs` in `asia-south1`; VoiceHR logs are excluded from the global `_Default` bucket | `setup_gcp.sh` |
| Cloud Trace | Google-managed, 30 days | Spans carry no transcripts, names or IDs, only hashes and timings |

**Cross-border transfers.**
- DPDP s.16 allows transfers unless the government restricts a country. No restriction list had been notified when this was written.
- For EU data, India has no adequacy decision, so transfers rely on the SCCs in Google's CDPA plus a transfer impact assessment.

## Google Cloud terms relied on

- **Training:** Service Specific Terms §18 says Google will not use Customer Data to train or fine-tune models without permission.
- **Abuse monitoring:** Google may log prompts that its classifiers flag, for review. Customers under a Google Cloud Master Agreement are reported to be exempt by default; others can ask their account team. Confirm which applies to your billing account.
- **Zero data retention**, per Google's ZDR page:
  - turn caching off (done in `setup_gcp.sh`);
  - leave session resumption off (done by default);
  - leave request-response logging off (VoiceHR does not use it);
  - avoid Grounding with Google Search or Maps (VoiceHR uses neither).
- **Incidents:** under the CDPA, Google notifies incidents "without undue delay". Our own 72-hour clock is below.

## Security safeguards (DPDP Rule 6, GDPR Art. 32)

[SECURITY.md](SECURITY.md) has the full threat model.

| Rule 6(1) | Control |
|---|---|
| (a) encryption, masking, tokenisation | TLS everywhere. Google default encryption at rest. Users pseudonymised with a salted HMAC. Tokens server-side only. |
| (b) access control | The employee's own HRMS token, with role checks in code and again in the HRMS. Least-privilege runtime service account. Per-secret IAM. |
| (c) visibility, logs, monitoring | Structured audit log, traces, metrics, event-loop watchdog |
| (d) continuity | Stateless restarts fail safe: pending actions are dropped and never executed. HRMS writes are idempotent. |
| (e) keep logs for one year | 400-day regional log bucket (`AUDIT_RETENTION_DAYS`; the config refuses less than 365) |
| (f) contract terms with processors | Google CDPA. The employer–Ziantrix contract is an open item. |
| (g) organisational measures | This document, the runbook below and the release gate |

## Breach response (DPDP Rule 7, GDPR Arts. 33–34)

1. **Detect and contain:**
   - revoke sessions by rotating `voicehr-session-secret`, which invalidates every cookie;
   - rotate `voicehr-hash-salt` if pseudonyms are exposed;
   - scale the service to zero if needed.
2. **Assess** from the audit log and traces: which pseudonymous users, which actions, which time window. Map hashes to people only inside the employer's HRMS.
3. **Notify:**
   - The employer (the fiduciary or controller) immediately.
   - Under DPDP, the employer informs the Data Protection Board and each affected person without delay, and gives the Board a detailed report **within 72 hours**: facts, cause, mitigation, findings and the notices sent.
   - Under GDPR, the supervisory authority within 72 hours, and individuals without undue delay if the risk is high.
4. **Record** the incident, decisions and timeline. Review the controls afterwards.

## Open items outside the code

| Item | Owner |
|---|---|
| Data processing agreement between the employer and Ziantrix (DPDP s.8(2) and Rule 6(1)(f); GDPR Art. 28(3)) | Legal |
| Name the grievance officer or DPO and set `PRIVACY_CONTACT` and `PRIVACY_CONTROLLER` | Employer |
| DPIA sign-off. GDPR Art. 35 applies: employees, new technology and voice. DPDP requires one only for Significant Data Fiduciaries. This document is the technical input. | Employer DPO |
| Confirm abuse-monitoring status for the billing account. For guaranteed in-India ML processing, buy Single Zone Provisioned Throughput. | Ziantrix and Google account team |
| Run `infra/setup_gcp.sh` with `roles/aiplatform.admin` to apply the cache setting, the regional log bucket and regional secrets | Ziantrix ops |
| Employees under 18: verifiable guardian consent (DPDP s.9, Rule 10) if any exist | Employer HR |
| EU use: Art. 6(3) assessment record and Art. 49(2) registration; SCC transfer impact assessment | Legal |
| DPDP Rules commencement: notice, security, breach and rights obligations apply from **13 May 2027** (Rule 1). VoiceHR meets them now. | — |
