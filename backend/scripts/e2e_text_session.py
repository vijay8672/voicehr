"""End-to-end smoke test over the real WebSocket + real Gemini Live (typed turns, audio replies).

Starts nothing itself: run the backend first (MOCK_HRMS=true), then:
  python -m scripts.e2e_text_session --base http://localhost:8080 --user priya \
      --turns "naaku repu casual leave kavali" "avunu"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import time

import httpx
import websockets


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8080")
    ap.add_argument("--user", default="priya")
    ap.add_argument("--origin", default="http://localhost:4000")
    ap.add_argument("--turns", nargs="+", default=["naaku repu casual leave kavali", "avunu"])
    a = ap.parse_args()
    # Optional: reach a Cloud Run service that still requires IAM (ID_TOKEN=$(gcloud auth print-identity-token)).
    token = os.environ.get("ID_TOKEN", "")
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(base_url=a.base, headers=auth) as http:
        (await http.post("/api/auth/mock-login", json={"username": a.user})).raise_for_status()
        ticket = (await http.post("/api/voice/ticket")).json()["ticket"]
    ws_url = a.base.replace("http", "ws", 1) + f"/ws/voice?ticket={ticket}"
    async with websockets.connect(ws_url, origin=a.origin, max_size=None, additional_headers=auth) as ws:
        audio = 0
        pending = list(a.turns)
        turn_done = 0
        t_sent = None
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30)
            except TimeoutError:
                print("timeout waiting for server")
                break
            if isinstance(raw, bytes):
                audio += len(raw)
                continue
            ev = json.loads(raw)
            t = ev.get("type")
            if t == "transcript" and ev.get("role") == "agent":
                print(ev["text"], end="", flush=True)
            elif t == "timeline" and ev.get("status") != "running":
                print(f"\n  [timeline] {ev['kind']}: {ev['title']} ({ev.get('status')}) {ev.get('detail', '')[:90]}"
                      f" {str(round(ev['ms'])) + 'ms' if 'ms' in ev else ''}")
            elif t == "latency":
                print(f"\n  [latency] ttfa={ev['ttfa_ms']} ms tools={ev['with_tools']}")
            elif t == "confirmation":
                print(f"\n  [confirmation] {ev.get('state')} {ev.get('readback', '')}")
            elif t in ("error", "ready", "session_end"):
                print(f"\n  [{t}] {json.dumps(ev)[:300]}")
                if t == "error":
                    break
            elif t == "turn_complete":
                turn_done += 1
                print(f"\n--- turn complete ({audio} audio bytes so far)")
                if pending:
                    await asyncio.sleep(0.5)
                    nxt = pending.pop(0)
                    print(f">>> USER: {nxt}")
                    t_sent = time.monotonic()
                    await ws.send(json.dumps({"type": "text", "text": nxt}))
                elif turn_done > len(a.turns):
                    break
        await ws.send(json.dumps({"type": "stop"}))
        _ = t_sent


if __name__ == "__main__":
    asyncio.run(main())
