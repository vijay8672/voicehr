"""Download the authenticated HRMS OpenAPI schema and report which VoiceHR endpoints it exposes.

Usage (credentials are read from the environment and never printed or stored):
  HRMS_USERNAME=... HRMS_PASSWORD=... HRMS_TENANT_SLUG=... python -m scripts.sync_openapi
Writes app/hrms/openapi.staging.json, which tests/test_contract_openapi.py checks the client against.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys

import httpx

from app.hrms.client import HRMSEndpoints, HttpHRMSClient

OUT = pathlib.Path(__file__).resolve().parents[1] / "app" / "hrms" / "openapi.staging.json"


async def main() -> int:
    base = os.environ.get("HRMS_BASE_URL", "https://staging.app.ziantrix.com/api/v1")
    user, pw = os.environ.get("HRMS_USERNAME"), os.environ.get("HRMS_PASSWORD")
    if not user or not pw:
        print("Set HRMS_USERNAME and HRMS_PASSWORD", file=sys.stderr)
        return 2
    client = HttpHRMSClient(base, tenant_slug=os.environ.get("HRMS_TENANT_SLUG", ""),
                            tenant_id=os.environ.get("HRMS_TENANT_ID", ""))
    tokens = await client.login(user, pw)
    async with httpx.AsyncClient(timeout=30) as http:
        r = await http.get(f"{base}/openapi.json", headers={"Authorization": f"Bearer {tokens.access_token}"})
        r.raise_for_status()
        spec = r.json()
    await client.aclose()
    OUT.write_text(json.dumps(spec, indent=1), encoding="utf-8")
    paths = spec.get("paths", {})
    prefix = "/api/v1"
    ep = HRMSEndpoints()
    print(f"saved {OUT.name}: {len(paths)} paths")
    for field, _path in vars(ep).items() if hasattr(ep, "__dict__") else ep.__dataclass_fields__.items():
        p = getattr(ep, field)
        if not p:
            continue
        full = prefix + p.replace("{id}", "{")
        hit = [k for k in paths if k.startswith(full.split("{")[0]) and (("{" in p) == ("{" in k))]
        print(f"  {field:22} {p:40} {'OK' if hit else 'MISSING'} {hit[:2]}")
    cancel = [k for k in paths if "leave" in k and any(w in k for w in ("cancel", "withdraw"))]
    print("  cancel/withdraw candidates:", cancel or "none")
    hol = [k for k in paths if "holiday" in k]
    print("  holiday candidates:", hol or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
