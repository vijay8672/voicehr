"""One set of Google Cloud credentials per process, shared by Gemini Live and Vertex AI Search.

Each Google client left to find credentials on its own calls ``google.auth.default()``. With a local
gcloud login that also runs the gcloud CLI to look up a project: 5-40 s on Windows, and the Discovery
Engine client does it synchronously, freezing the event loop (and every live voice stream) meanwhile.
Here credentials are loaded once, in a worker thread, at startup; the object refreshes its own token.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]


def load_credentials() -> Any:
    """Blocking: load credentials and fetch a first token. Run it in a thread."""
    import google.auth
    from google.auth import _cloud_sdk
    from google.auth.transport.requests import Request

    adc_file = _cloud_sdk.get_application_default_credentials_path()
    if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and os.path.isfile(adc_file):
        # Local `gcloud auth application-default login`: read the file directly (no gcloud CLI call).
        creds, _ = google.auth.load_credentials_from_file(adc_file, scopes=SCOPES)
    else:  # Cloud Run (metadata server) or an explicit key file
        creds, _ = google.auth.default(scopes=SCOPES)
    creds.refresh(Request())
    return creds


class GcpCredentials:
    def __init__(self) -> None:
        self._creds: Any = None
        self._lock = asyncio.Lock()

    async def get(self) -> Any:
        if self._creds is None:
            async with self._lock:
                if self._creds is None:
                    self._creds = await asyncio.to_thread(load_credentials)
        return self._creds

    def invalidate(self) -> None:
        """After a credentials failure, reload on next use (e.g. once the user has logged in again)."""
        self._creds = None
