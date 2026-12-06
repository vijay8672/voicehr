"""What VoiceHR holds about a person, for the privacy notice and data-subject requests.

VoiceHR is a processor for the employer (the data fiduciary / controller): the HR record itself lives
in the HRMS, which answers access and correction requests for it. VoiceHR keeps very little of its own,
and this module states exactly what, so the notice, the "download my data" export and the docs agree
(docs/PRIVACY.md is the full record of processing).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.config import Settings


# What VoiceHR does with each kind of data, and for how long. Shown in the app and exported to users.
def data_inventory(settings: Settings) -> list[dict[str, str]]:
    region = settings.gemini_location
    return [
        {"data": "Your voice (audio)",
         "use": f"Streamed to Google Gemini on Vertex AI ({region}) to understand and answer you",
         "kept": "Not recorded or stored by VoiceHR. Google does not train on it."},
        {"data": "What you said and the assistant's replies (transcript)",
         "use": "Shown on your screen; used to check your yes or no before anything is submitted",
         "kept": "Only in memory during the conversation; gone when it ends"},
        {"data": "Your reply to a 'Shall I go ahead?' question",
         "use": f"If the app cannot tell whether it was a yes or a no, a separate Gemini check ({region}) "
                "reads only that reply and a summary of the request, without your name",
         "kept": "Not stored by VoiceHR. Google does not train on it."},
        {"data": "HR requests you confirm (leave, check-in, approvals)",
         "use": "Sent to your company's HR system with your own login; VoiceHR never uses an admin account",
         "kept": "In the HR system, under your company's rules"},
        {"data": "Activity record (what was submitted, when, request number, a pseudonymous ID)",
         "use": "Security and proof of what was submitted on your behalf",
         "kept": f"{settings.audit_retention_days} days in Google Cloud Logging ({settings.log_region}); "
                 "no names, no transcript, no audio"},
        {"data": "Your login session with the HR system",
         "use": "To act as you in the HR system",
         "kept": f"Server memory only, until you log out or after {settings.session_ttl_s // 3600} hours; "
                 "never sent to your browser"},
        {"data": "Timings and counts (latency, number of turns)",
         "use": "Keeping the service fast and reliable",
         "kept": "Pseudonymous; traces 30 days"},
    ]


def privacy_config(settings: Settings) -> dict[str, Any]:
    """The public part: notice version, contact and processing facts the UI shows before the mic opens."""
    return {
        "notice_version": settings.privacy_notice_version,
        "contact": settings.privacy_contact or None,
        "controller": settings.privacy_controller or None,
        "region": settings.gemini_location,
        "audit_retention_days": settings.audit_retention_days,
        "inventory": data_inventory(settings),
    }


def my_data_export(settings: Settings, *, profile: dict[str, Any], user_hash: str,
                   audit_records: list[dict[str, Any]], session_expires_at: float) -> dict[str, Any]:
    """Everything VoiceHR itself holds about the signed-in person, in one portable JSON document."""
    return {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "notice_version": settings.privacy_notice_version,
        "who_holds_your_hr_record": "Your employer's HR system. Ask HR for access or correction of it.",
        "you": profile,
        "pseudonymous_id": user_hash,
        "login_session_expires_at": dt.datetime.fromtimestamp(session_expires_at, dt.UTC).isoformat(),
        "activity_records": audit_records,
        "not_held_by_voicehr": ["audio recordings", "voiceprints or voice identification",
                                "emotion or sentiment analysis", "transcripts after a conversation ends"],
        "how_we_use_data": data_inventory(settings),
        "contact": settings.privacy_contact or None,
    }
