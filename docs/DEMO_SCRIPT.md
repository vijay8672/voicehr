# Demo script (3 minutes)

**Setup**: open `/demo` on a laptop with a headset mic. Sign in as **Priya Reddy** (employee, Telugu) on the left and **Anil Sharma** (manager) on the right. With `MOCK_HRMS=true`, the sign-in buttons appear directly. Dates below assume the demo runs on Thursday 3 December 2026. Relative dates ("repu", "next Monday") always resolve against the real day in IST.

**Background noise** (the shop-floor story): play a royalty-free factory or warehouse ambience loop at low volume from a second device about 1 m from the mic. Good sources are "factory ambience" or "warehouse machinery" on freesound.org (CC0 filter) or the YouTube Audio Library. Keep it around 55–60 dB at the mic, which is loud enough to hear in the recording but below the speaker. The browser's noise suppression removes steady hum before audio reaches Gemini, so the hum alone should not start a turn, even though speech-start detection is set to HIGH so soft voices are caught. In a very loud venue, set `VAD_START_SENSITIVITY=LOW`. Show that by staying quiet for 5 seconds at the start.

| # | Who | Say | What to point at |
|---|---|---|---|
| 1 | Priya | *(click the mic, wait for the greeting)* | Gemini greets in Telugu, because her profile language is te-IN. The language badge shows **Telugu**. |
| 2 | Priya | "Naaku repu casual leave kavali." | Timeline: Heard → `get_my_leave_balances` → `prepare_leave_request`. The read-back is in **Tenglish**: "Casual leave, Friday 4 December. You will have N casual leave left. Shall I go ahead?" (N comes from her live HRMS balance) The confirmation card shows a 90 s countdown. |
| 3 | Priya | **Interrupt mid-read-back**: "Kaadu kaadu, Monday ki marchandi." | Barge-in: the audio stops instantly (playback flushed) and the **Barge-ins** counter goes up. The correction cancels the old pending action, and a new read-back for Monday 7 December arrives. |
| 4 | Priya | "Avunu, cheyyi." | Confirm is authorized server-side (an affirmative user turn *after* the read-back). Timeline: **HRMS write** → "Manager notified by HRMS". The left "My leave" list shows *pending*, and the right "Pending approvals" list updates. |
| 5 | Priya | "Week after next Monday to Wednesday kuda leave kavali." | **Out of policy**: blackout (quarterly stock audit). The agent explains why and offers the next free working day. Nothing is written. |
| 6 | Anil | *(click the right mic; it takes over the single live mic)* "Pending approvals kya hain?" | The manager hears Hindi or Hinglish. Two requests: Suresh (next Thursday) and Priya (Monday). |
| 7 | Anil | "Priya ki leave approve karo." | The read-back names Priya, the dates and the action. Say "Haan, kar do." HRMS write. On the left, Priya's request turns **approved**. If Priya's session is still open, she hears "[HRMS update] your leave was approved". |

**Close on the metrics bar**: TTFA p50 and p95 (the target is under 1.5 s on tool turns, and we measured about 0.85–1.1 s in asia-south1), HRMS writes, clarifications, out-of-policy refusals and barge-ins.

## Alternates (if something goes off script)

- **Ravi Kumar** (Hindi): "Mujhe kal se do din ki casual leave chahiye." He has only 0.5 CL left, so the agent explains this and offers the leave types that still have balance (sick or earned leave). Nothing is prepared.
- **Suresh Yadav**: "Earned leave apply karo." He is on probation and not eligible, so the agent says so and offers casual leave.
- **Policy question** (grounded): "Sick leave ki enni rojulu tarvata apply cheyochu?" → `get_leave_policy` → a Vertex AI Search summary with a citation (backdating up to 3 days).
- **Undo** (Priya, right after step 4): "Wait, adi undo cheyyi." → `undo_last_action` withdraws the request she just filed, with its own read-back and confirmation.
- **Check-in**: "Check in cheyyi" → read-back with the time → "avunu".
- **Typed input**: if the venue mic fails, type into the box under the transcript. Replies are still spoken, and confirmations still need a typed or tapped "yes".

## Recording tips

- Use Chrome. Allow the microphone. Use a headset so the speaker audio doesn't echo back into the mic.
- Hit `/healthz` and `/readyz` once before recording, so the min instance is warm and the HRMS is reachable.
- Zoom the browser to 90% so both panels and the metrics bar fit at 1080p.
