"""Contract check against the real HRMS OpenAPI schema (run scripts/sync_openapi.py first)."""

import json
import pathlib

import pytest

from app.hrms.client import HRMSEndpoints

SPEC = pathlib.Path(__file__).resolve().parents[1] / "app" / "hrms" / "openapi.staging.json"

pytestmark = pytest.mark.skipif(not SPEC.exists(), reason="openapi.staging.json not synced (needs credentials)")

CONFIRMED = ("login", "attendance_status", "check_in", "check_out", "leave_balances", "leave_policies",
             "leave_requests", "leave_batch_validate", "approvals", "approve", "reject")


def _paths() -> dict:
    return json.loads(SPEC.read_text(encoding="utf-8"))["paths"]


@pytest.mark.parametrize("field", CONFIRMED)
def test_endpoint_exists(field: str) -> None:
    path = "/api/v1" + getattr(HRMSEndpoints(), field)
    paths = _paths()
    norm = {k.replace("{request_id}", "{id}").replace("{leave_id}", "{id}") for k in paths}
    assert path in norm or path in paths, f"{path} not in HRMS schema"


def test_leave_create_fields() -> None:
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    schemas = spec.get("components", {}).get("schemas", {})
    lc = schemas.get("LeaveCreate")
    if lc is None:
        pytest.skip("LeaveCreate schema not named in spec")
    props = set(lc.get("properties", {}))
    assert {"leave_type_id", "start_date", "end_date"} <= props
