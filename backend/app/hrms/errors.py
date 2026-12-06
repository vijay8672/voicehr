"""HRMS error hierarchy. The HRMS speaks RFC 7807 problem+json (``type/title/status/detail/error``)."""

from __future__ import annotations

from typing import Any


class HRMSError(Exception):
    """Base error. ``detail`` is safe to show to the user; it never includes tokens."""

    status: int = 500
    code: str = "HRMS_ERROR"

    def __init__(self, detail: str = "", *, status: int | None = None, code: str | None = None,
                 field_errors: list[dict[str, Any]] | None = None, request_id: str | None = None) -> None:
        super().__init__(detail or self.code)
        self.detail = detail or self.code
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code
        self.field_errors = field_errors or []
        self.request_id = request_id


class HRMSAuthError(HRMSError):
    status = 401
    code = "UNAUTHORIZED"


class HRMSForbiddenError(HRMSError):
    status = 403
    code = "FORBIDDEN"


class HRMSNotFoundError(HRMSError):
    status = 404
    code = "NOT_FOUND"


class HRMSConflictError(HRMSError):
    status = 409
    code = "CONFLICT"


class HRMSValidationError(HRMSError):
    status = 422
    code = "VALIDATION_ERROR"


class HRMSRateLimitError(HRMSError):
    status = 429
    code = "RATE_LIMITED"


class HRMSUnavailableError(HRMSError):
    status = 503
    code = "HRMS_UNAVAILABLE"


class HRMSNotSupportedError(HRMSError):
    """The HRMS does not expose this operation (e.g. no cancel/withdraw endpoint)."""

    status = 501
    code = "NOT_SUPPORTED"


_BY_STATUS: dict[int, type[HRMSError]] = {
    400: HRMSValidationError,
    401: HRMSAuthError,
    403: HRMSForbiddenError,
    404: HRMSNotFoundError,
    405: HRMSNotSupportedError,
    409: HRMSConflictError,
    422: HRMSValidationError,
    429: HRMSRateLimitError,
}


def error_from_response(status: int, body: Any) -> HRMSError:
    """Map an HTTP status + problem+json body to a typed error."""
    detail = ""
    code: str | None = None
    fields: list[dict[str, Any]] = []
    request_id = None
    if isinstance(body, dict):
        detail = str(body.get("detail") or body.get("message") or body.get("title") or "")
        code = body.get("error") or None
        raw_errors = body.get("errors")
        if isinstance(raw_errors, list):
            fields = [e for e in raw_errors if isinstance(e, dict)]
        request_id = body.get("request_id")
    cls = _BY_STATUS.get(status)
    if cls is None:
        cls = HRMSUnavailableError if status >= 500 else HRMSError
    return cls(detail, status=status, code=code, field_errors=fields, request_id=request_id)
