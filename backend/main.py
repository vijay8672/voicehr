"""Local entry point: `python main.py` starts the backend on http://localhost:8080.

Same as `uvicorn app.main:app --port 8080`. HOST and PORT can be overridden through the environment.
Cloud Run does not use this file; the Dockerfile starts Uvicorn directly.
"""

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8080")),
        proxy_headers=True,
        ws="websockets-sansio",
        ws_per_message_deflate=False,  # PCM audio barely compresses; deflate only costs CPU and latency
        ws_max_size=1024 * 1024,  # frames are 640 B of audio or small JSON; 16 MB default is needless exposure
        timeout_graceful_shutdown=8,  # Cloud Run sends SIGKILL 10 s after SIGTERM: end sessions cleanly first
    )
