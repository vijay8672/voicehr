"""Gemini function declarations plus their server-side execution.

Design rules:

* Each declaration has a strict JSON schema, and every argument is validated again server-side with Pydantic.
* Writes are two-phase: ``prepare_*`` validates deterministically and returns a read-back, then
  ``confirm_pending_action`` executes only if :class:`PendingActionStore` authorizes it.
* Role checks happen here too. Manager tools are not even declared to employees, and if one is called
  anyway, it is refused.
* Every call is timed, counted, shown on the UI timeline, and rate-limited per session.
* Results are small JSON objects with a ``status`` and, where useful, ``say``: what the agent should
  convey, which the model translates into the user's language.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable
from typing import Any, Literal

import structlog
from google.genai import types
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.confirmation import ActionKind, PendingAction, PendingStatus, RejectReason
from app.agent.context import AgentContext
from app.agent.dates import resolve_date
from app.agent.validation import LeaveArgs, Verdict, validate_leave
from app.core.calendar import fmt_days, spoken_date
from app.grounding.policy_search import policy_facts
from app.hrms.errors import (
    HRMSAuthError,
    HRMSError,
    HRMSForbiddenError,
    HRMSUnavailableError,
)
from app.hrms.models import AttendanceWrite, LeaveRequest
from app.observability.events import timeline_step
from app.observability.tracing import tracer
from app.security.ratelimit import TokenBucket

log = structlog.get_logger(__name__)

# --------------------------------------------------------------------------------------- schemas
_STR = {"type": "string"}


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or []}


TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "get_my_attendance_status": {
        "description": "Get the user's attendance status for today: checked in or not, times, shift, hours worked.",
        "parameters": _obj({}),
    },
    "get_my_leave_balances": {
        "description": "Get the user's leave balances (available, used, pending) for every leave type.",
        "parameters": _obj({}),
    },
    "get_leave_types": {
        "description": "List the leave types the company offers.",
        "parameters": _obj({}),
    },
    "get_my_leave_requests": {
        "description": "List the user's recent and upcoming leave requests with their status (pending/approved/rejected).",
        "parameters": _obj({}),
    },
    "get_leave_policy": {
        "description": (
            "Answer a question about HR or leave policy (blackout periods, holidays, weekly offs, rules) "
            "using grounded policy documents. Use it for any policy question and never answer policy from memory."
        ),
        "parameters": _obj({"question": {**_STR, "description": "The user's policy question, in English.",
                                         "maxLength": 300}}),
    },
    "list_pending_approvals": {
        "description": "Manager only. List leave requests waiting for this manager's approval.",
        "parameters": _obj({}),
    },
    "prepare_check_in": {
        "description": "Step 1 of checking the user in. Returns a read-back that you must speak, then ask 'Shall I go ahead?'.",
        "parameters": _obj({"note": {**_STR, "description": "Optional short note.", "maxLength": 200}}),
    },
    "prepare_check_out": {
        "description": "Step 1 of checking the user out. Returns a read-back that you must speak, then ask 'Shall I go ahead?'.",
        "parameters": _obj({"note": {**_STR, "description": "Optional short note.", "maxLength": 200}}),
    },
    "prepare_leave_request": {
        "description": (
            "Step 1 of applying for leave. The server validates type, dates, balance, overlaps, blackout and "
            "holidays. Pass dates exactly as the user said them (e.g. 'repu', 'kal', 'parso', 'ee shukravaram', "
            "'next Friday') or as YYYY-MM-DD; the server resolves them in IST. If status is ok, speak the readback "
            "and ask 'Shall I go ahead?'. If needs_clarification, ask one short question. If out_of_policy, "
            "explain in one sentence and offer the alternatives. Call again after any correction."
        ),
        "parameters": _obj({
            "leave_type": {**_STR, "description": "Leave type as spoken, e.g. casual, sick, earned, CL, SL.",
                           "maxLength": 60},
            "start_date": {**_STR, "description": "First day: the user's words or YYYY-MM-DD.", "maxLength": 60},
            "end_date": {**_STR, "description": "Last day if a range. Omit for a single day.", "maxLength": 60},
            "num_days": {"type": "integer", "description": "Number of working days, if the user gave a count "
                                                            "instead of an end date.", "minimum": 1, "maximum": 31},
            "half_day": {"type": "boolean", "description": "True only if the user asked for a half day."},
            "half_day_period": {**_STR, "enum": ["first_half", "second_half"],
                                "description": "first_half = morning, second_half = afternoon."},
            "reason": {**_STR, "maxLength": 300,
                       "description": "Optional short neutral reason (e.g. unwell, personal). Never medical details."},
        }, ["leave_type", "start_date"]),
    },
    "prepare_approval_decision": {
        "description": (
            "Manager only. Step 1 of approving or rejecting a team member's pending leave. Identify the "
            "request by request_id, or by employee_name in Latin script (e.g. 'Priya'), optionally with the "
            "date. Rejection needs a reason. Speak the readback and ask 'Shall I go ahead?'."
        ),
        "parameters": _obj({
            "request_id": {**_STR, "maxLength": 64},
            "employee_name": {**_STR, "description": "Name in Latin script.", "maxLength": 80},
            "date": {**_STR, "description": "A date inside the leave, as spoken or YYYY-MM-DD.", "maxLength": 60},
            "decision": {**_STR, "enum": ["approve", "reject"]},
            "reason": {**_STR, "maxLength": 300,
                       "description": "Required for reject. Work-related and neutral; no health or personal details."},
        }, ["decision"]),
    },
    "confirm_pending_action": {
        "description": (
            "Step 2: execute the prepared action. Call ONLY after you spoke the readback AND the user then "
            "clearly said yes. The server checks this independently and refuses otherwise; if refused, follow "
            "the 'say' guidance."
        ),
        "parameters": _obj({"pending_action_id": {**_STR, "maxLength": 32}}, ["pending_action_id"]),
    },
    "cancel_pending_action": {
        "description": "Cancel the prepared action when the user says no or changes their mind.",
        "parameters": _obj({"pending_action_id": {**_STR, "maxLength": 32}}, ["pending_action_id"]),
    },
    "undo_last_action": {
        "description": (
            "The user wants to undo their last leave request in this conversation. Prepares a withdrawal (needs "
            "confirmation) if the HR system allows it and the request is still pending; otherwise explains and "
            "offers escalation to HR."
        ),
        "parameters": _obj({}),
    },
    "escalate_to_hr": {
        "description": (
            "Hand the case to a human HR officer: out-of-policy requests the user still wants, emergencies, "
            "complaints, or anything you cannot resolve. Summarise in English without extra personal details."
        ),
        "parameters": _obj({
            "summary": {**_STR, "description": "One or two sentences.", "maxLength": 500},
            "category": {**_STR, "enum": ["leave_exception", "policy_question", "attendance_correction",
                                          "payroll", "grievance", "other"]},
        }, ["summary", "category"]),
    },
}

MANAGER_ONLY = {"list_pending_approvals", "prepare_approval_decision"}
WRITE_TOOLS = {"prepare_check_in", "prepare_check_out", "prepare_leave_request", "prepare_approval_decision",
               "confirm_pending_action", "undo_last_action"}


def _to_schema(js: dict[str, Any]) -> types.Schema:
    """Convert our JSON-schema subset to ``types.Schema`` (the OpenAPI subset every Gemini API accepts)."""
    kw: dict[str, Any] = {"type": js["type"].upper()}
    if "description" in js:
        kw["description"] = js["description"]
    if "enum" in js:
        kw["enum"] = js["enum"]
    if "minimum" in js:
        kw["minimum"] = js["minimum"]
    if "maximum" in js:
        kw["maximum"] = js["maximum"]
    if "maxLength" in js:
        kw["max_length"] = js["maxLength"]
    if js["type"] == "object":
        kw["properties"] = {k: _to_schema(v) for k, v in js.get("properties", {}).items()}
        if js.get("required"):
            kw["required"] = js["required"]
    return types.Schema(**kw)


def function_declarations(*, is_manager: bool) -> list[types.FunctionDeclaration]:
    decls = []
    for name, spec in TOOL_SCHEMAS.items():
        if name in MANAGER_ONLY and not is_manager:
            continue
        params = spec["parameters"]
        decls.append(types.FunctionDeclaration(
            name=name,
            description=spec["description"],
            parameters=_to_schema(params) if params.get("properties") else None,
            # Writes must finish before the model speaks again, so the read-back is grounded in the result.
            behavior=types.Behavior.BLOCKING,
        ))
    return decls


# ------------------------------------------------------------------------------- arg models
class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NoArgs(_Args):
    pass


class NoteArgs(_Args):
    note: str | None = Field(default=None, max_length=200)


class PolicyArgs(_Args):
    question: str | None = Field(default=None, max_length=300)


class ApprovalArgs(_Args):
    request_id: str | None = Field(default=None, max_length=64, pattern=r"^[\w\-]+$")
    employee_name: str | None = Field(default=None, max_length=80)
    date: str | None = Field(default=None, max_length=60)
    decision: Literal["approve", "reject"]
    reason: str | None = Field(default=None, max_length=300)


class PendingIdArgs(_Args):
    pending_action_id: str = Field(max_length=32)


class EscalateArgs(_Args):
    summary: str = Field(min_length=3, max_length=500)
    category: Literal["leave_exception", "policy_question", "attendance_correction", "payroll", "grievance", "other"]


class _LeaveArgsStrict(LeaveArgs):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


ARG_MODELS: dict[str, type[BaseModel]] = {
    "get_my_attendance_status": NoArgs, "get_my_leave_balances": NoArgs, "get_leave_types": NoArgs,
    "get_my_leave_requests": NoArgs, "get_leave_policy": PolicyArgs, "list_pending_approvals": NoArgs,
    "prepare_check_in": NoteArgs, "prepare_check_out": NoteArgs, "prepare_leave_request": _LeaveArgsStrict,
    "prepare_approval_decision": ApprovalArgs, "confirm_pending_action": PendingIdArgs,
    "cancel_pending_action": PendingIdArgs, "undo_last_action": NoArgs, "escalate_to_hr": EscalateArgs,
}


def _norm_name(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(garu|ji|sir|madam|ka|ki|ke|di|da)\b", " ", s)
    return re.sub(r"[^a-z ]", " ", s).strip()


def _when(r: LeaveRequest) -> str:
    if r.start_date == r.end_date:
        return spoken_date(r.start_date)
    return f"{spoken_date(r.start_date)} to {spoken_date(r.end_date)}"


# ----------------------------------------------------------------------------------- executor
class ToolExecutor:
    """Executes Gemini tool calls for one conversation. It is stateless apart from ``AgentContext``."""

    def __init__(self, ctx: AgentContext, *, rate_per_min: int = 60) -> None:
        self.ctx = ctx
        self._bucket = TokenBucket(rate_per_min, per_seconds=60)
        self._handlers: dict[str, Callable[[Any], Awaitable[dict[str, Any]]]] = {
            "get_my_attendance_status": self.get_my_attendance_status,
            "get_my_leave_balances": self.get_my_leave_balances,
            "get_leave_types": self.get_leave_types,
            "get_my_leave_requests": self.get_my_leave_requests,
            "get_leave_policy": self.get_leave_policy,
            "list_pending_approvals": self.list_pending_approvals,
            "prepare_check_in": self.prepare_check_in,
            "prepare_check_out": self.prepare_check_out,
            "prepare_leave_request": self.prepare_leave_request,
            "prepare_approval_decision": self.prepare_approval_decision,
            "confirm_pending_action": self.confirm_pending_action,
            "cancel_pending_action": self.cancel_pending_action,
            "undo_last_action": self.undo_last_action,
            "escalate_to_hr": self.escalate_to_hr,
        }

    async def execute(self, name: str, raw_args: dict[str, Any] | None, call_id: str | None = None) -> dict[str, Any]:
        """Entry point for every function call coming from Gemini (traced as ``tool.<name>``)."""
        known = name if name in self._handlers else "unknown"
        with tracer().start_as_current_span(f"tool.{known}", attributes={"tool.name": known}) as span:
            result = await self._execute(name, raw_args, call_id)
            status = str(result.get("status", "ok"))
            span.set_attribute("tool.status", status)
            codes = result.get("reason_codes") or result.get("error_code")
            if codes:
                span.set_attribute("tool.reason_codes", [str(c) for c in codes] if isinstance(codes, list) else [str(codes)])
            if status == "error":
                span.set_status(Status(StatusCode.ERROR, str(result.get("error_code", ""))))
            return result

    async def _execute(self, name: str, raw_args: dict[str, Any] | None, call_id: str | None) -> dict[str, Any]:
        step_id = f"tool-{call_id or name}-{time.monotonic_ns()}"
        started = time.perf_counter()
        ctx = self.ctx
        if name not in self._handlers:
            return {"status": "error", "error_code": "UNKNOWN_TOOL", "say": "That action is not available."}
        if name in MANAGER_ONLY and not ctx.is_manager:
            return {"status": "error", "error_code": "FORBIDDEN", "say": "Only managers can do that."}
        if not self._bucket.take():
            return {"status": "error", "error_code": "RATE_LIMITED", "say": "Too many requests. Please wait a moment."}
        try:
            args = ARG_MODELS[name].model_validate(raw_args or {})
        except ValidationError as exc:
            fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
            ctx.metrics.record_tool(name, 0, ok=False)
            return {"status": "error", "error_code": "INVALID_ARGUMENTS", "fields": fields,
                    "say": "Ask the user to repeat the details."}

        await ctx.emit(timeline_step(step_id, "tool", _TOOL_TITLES.get(name, name), status="running"))
        ok = True
        try:
            result = await self._handlers[name](args)
        except HRMSAuthError:
            ok = False
            result = {"status": "error", "error_code": "SESSION_EXPIRED",
                      "say": "Your HR session expired. Please log in again."}
        except HRMSForbiddenError as exc:
            ok = False
            result = {"status": "error", "error_code": "FORBIDDEN", "say": exc.detail}
        except HRMSUnavailableError:
            ok = False
            result = {"status": "error", "error_code": "HRMS_UNAVAILABLE",
                      "say": "The HR system is not responding right now. Nothing was submitted. Try again shortly."}
        except HRMSError as exc:
            ok = False
            result = {"status": "error", "error_code": exc.code, "say": exc.detail}
        ms = (time.perf_counter() - started) * 1000
        ctx.metrics.record_tool(name, ms, ok=ok and result.get("status") != "error")
        status = result.get("status", "ok")
        ui_status = {"error": "error", "needs_clarification": "waiting", "out_of_policy": "error",
                     "awaiting_confirmation": "waiting", "refused": "error", "cancelled": "cancelled"}.get(status, "ok")
        await ctx.emit(timeline_step(step_id, "tool", _TOOL_TITLES.get(name, name), status=ui_status, ms=ms,
                                     detail=_timeline_detail(name, result)))
        log.info("tool.call", tool=name, status=status, ms=round(ms, 1), session_id=ctx.session_id,
                 user_hash=ctx.user_hash, reason_codes=result.get("reason_codes") or result.get("error_code"))
        return result

    # --------------------------------------------------------------------------------- reads
    async def get_my_attendance_status(self, _: NoArgs) -> dict[str, Any]:
        s = await self.ctx.hrms.get_attendance_status(await self.ctx.token())
        return {
            "status": "ok",
            "checked_in": s.is_checked_in,
            "check_in_time": s.check_in_time.astimezone(self.ctx.now().tzinfo).strftime("%I:%M %p")
            if s.check_in_time else None,
            "check_out_time": s.check_out_time.astimezone(self.ctx.now().tzinfo).strftime("%I:%M %p")
            if s.check_out_time else None,
            "session_state": s.session_state,
            "hours_worked": s.hours_worked,
            "shift": s.shift,
        }

    async def get_my_leave_balances(self, _: NoArgs) -> dict[str, Any]:
        bals = await self.ctx.hrms.get_leave_balances(await self.ctx.token(), include_ineligible=True)
        return {"status": "ok", "balances": [
            {"type": b.leave_type_name, "available": b.available, "used": b.used, "pending": b.pending,
             **({"eligible": False, "note": b.ineligible_reason} if not b.eligible else {})}
            for b in bals
        ]}

    async def get_leave_types(self, _: NoArgs) -> dict[str, Any]:
        lts = await self.ctx.hrms.list_leave_types(await self.ctx.token())
        return {"status": "ok", "leave_types": [
            {"name": t.name, "code": t.code, "half_day_allowed": t.allow_half_day} for t in lts]}

    async def get_my_leave_requests(self, _: NoArgs) -> dict[str, Any]:
        since = self.ctx.today().replace(day=1)
        reqs = await self.ctx.hrms.list_my_leave_requests(await self.ctx.token(), since=since)
        reqs = sorted(reqs, key=lambda r: r.start_date)[:10]
        return {"status": "ok", "requests": [
            {"id": r.id, "type": r.leave_type_name, "when": _when(r), "days": r.days, "status": r.status,
             **({"rejection_reason": r.rejection_reason} if r.rejection_reason else {})} for r in reqs]}

    async def get_leave_policy(self, args: PolicyArgs) -> dict[str, Any]:
        q = (args.question or "leave policy").strip()
        token = await self.ctx.token()
        today = self.ctx.today()
        years = [today.year, today.year + 1] if today.month == 12 else [today.year]
        # Search and the HRMS reads are independent: run them together to keep the voice turn short.
        search_task = asyncio.ensure_future(self.ctx.policy_search.search(q))
        policy, per_year = await asyncio.gather(
            self.ctx.hrms.get_leave_policy(token),
            asyncio.gather(*(self.ctx.hrms.list_holidays(token, y) for y in years)))
        grounded = await search_task
        holidays = [h for hs in per_year for h in hs]
        facts = policy_facts(policy, holidays, today)
        out: dict[str, Any] = {"status": "ok", "hrms_facts": facts.answer, "citations": list(facts.citations)}
        if grounded:
            out["answer"] = grounded.answer
            out["citations"] = grounded.citations + out["citations"]
            out["source"] = grounded.source
        else:
            out["source"] = facts.source
        out["say"] = ("Answer only from this result (policy passages and HRMS facts), in one or two short sentences, "
                      "in the user's language. If it does not answer the question, say so and offer to escalate to HR.")
        return out

    async def list_pending_approvals(self, _: NoArgs) -> dict[str, Any]:
        reqs = await self.ctx.hrms.list_pending_approvals(await self.ctx.token())
        return {"status": "ok", "count": len(reqs), "pending": [
            {"request_id": r.id, "employee": r.employee_name, "type": r.leave_type_name, "when": _when(r),
             "days": r.days, "reason": r.reason} for r in reqs[:10]]}

    # ------------------------------------------------------------------------- attendance
    async def _prepare_attendance(self, kind: ActionKind, args: NoteArgs) -> dict[str, Any]:
        ctx = self.ctx
        s = await ctx.hrms.get_attendance_status(await ctx.token())
        now = ctx.now()
        if kind == ActionKind.CHECK_IN and s.is_checked_in:
            t = s.check_in_time.astimezone(now.tzinfo).strftime("%I:%M %p") if s.check_in_time else "earlier"
            ctx.metrics.out_of_policy += 1
            return {"status": "out_of_policy", "reason_codes": ["ALREADY_CHECKED_IN"],
                    "message": f"Already checked in today at {t}.", "alternatives": ["check out instead"]}
        if kind == ActionKind.CHECK_OUT and not s.is_checked_in:
            ctx.metrics.out_of_policy += 1
            return {"status": "out_of_policy", "reason_codes": ["NOT_CHECKED_IN"],
                    "message": "You have not checked in yet today.", "alternatives": ["check in first"]}
        verb = "Check you in" if kind == ActionKind.CHECK_IN else "Check you out"
        where = " with your current location" if ctx.location else ""
        readback = f"{verb} now at {now.strftime('%I:%M %p').lstrip('0')}{where}. Shall I go ahead?"
        body = AttendanceWrite(
            coordinates=ctx.location.coordinates if ctx.location else None,
            accuracy_m=ctx.location.accuracy_m if ctx.location else None,
            notes=args.note, device_info="Ziantrix VoiceHR (web)",
        )
        card = {"title": "Check in" if kind == ActionKind.CHECK_IN else "Check out",
                "rows": [["Time", now.strftime("%I:%M %p").lstrip("0")],
                         ["Location", "Shared" if ctx.location else "Not shared"]]}
        pa = ctx.pending.create(kind, {"body": body.model_dump(mode="json")}, readback, card)
        await self._emit_confirmation(pa)
        return self._awaiting(pa)

    async def prepare_check_in(self, args: NoteArgs) -> dict[str, Any]:
        return await self._prepare_attendance(ActionKind.CHECK_IN, args)

    async def prepare_check_out(self, args: NoteArgs) -> dict[str, Any]:
        return await self._prepare_attendance(ActionKind.CHECK_OUT, args)

    # ------------------------------------------------------------------------------ leave
    async def prepare_leave_request(self, args: LeaveArgs) -> dict[str, Any]:
        ctx = self.ctx
        token = await ctx.token()
        today = ctx.today()
        types_ = await ctx.hrms.list_leave_types(token)
        balances = await ctx.hrms.get_leave_balances(token, include_ineligible=True)
        policy = await ctx.hrms.get_leave_policy(token)
        holidays = [h.date for h in await ctx.hrms.list_holidays(token, today.year)]
        holidays += [h.date for h in await ctx.hrms.list_holidays(token, today.year + 1)]
        holidays += [h.date for h in policy.holidays]
        existing = await ctx.hrms.list_my_leave_requests(token, since=today.replace(day=1))
        v = validate_leave(args, today=today, types=types_, balances=balances, policy=policy,
                           holidays=sorted(set(holidays)), existing=existing)

        if v.verdict == Verdict.OK and v.body is not None:
            server = await ctx.hrms.validate_leave(token, v.body)
            if server is not None and not server.valid:
                issue = server.issues[0] if server.issues else None
                ctx.metrics.out_of_policy += 1
                return {"status": "out_of_policy", "reason_codes": [i.code for i in server.issues] or ["HRMS_REJECTED"],
                        "message": issue.message if issue else "The HR system would reject this request.",
                        "alternatives": ["choose other dates", "escalate to HR"]}

        if v.verdict == Verdict.NEEDS_CLARIFICATION:
            ctx.metrics.clarifications += 1
            await ctx.emit(timeline_step(f"clar-{time.monotonic_ns()}", "intent", "Needs clarification",
                                         status="waiting", detail=", ".join(v.reasons)))
            return v.to_tool_result()
        if v.verdict == Verdict.OUT_OF_POLICY:
            ctx.metrics.out_of_policy += 1
            await ctx.emit(timeline_step(f"pol-{time.monotonic_ns()}", "intent", "Out of policy",
                                         status="error", detail=f"{', '.join(v.reasons)}: {v.message}"))
            return v.to_tool_result()

        assert v.body is not None and v.leave_type is not None and v.start and v.end
        card = {
            "title": "Leave request",
            "rows": [
                ["Type", v.leave_type.name],
                ["Dates", spoken_date(v.start) if v.start == v.end else f"{spoken_date(v.start)} to {spoken_date(v.end)}"],
                ["Days", fmt_days(v.days)],
                ["Balance after", f"{v.remaining_after:g}"],
                *([["Not counted", "; ".join(v.skipped)]] if v.skipped else []),
                *([["Reason", v.body.reason]] if v.body.reason else []),
            ],
        }
        pa = ctx.pending.create(ActionKind.LEAVE_REQUEST, {"body": v.body.model_dump(mode="json"),
                                                           "type_name": v.leave_type.name, "days": v.days},
                                v.readback, card)
        await self._emit_confirmation(pa)
        res = self._awaiting(pa)
        if v.assumptions:
            res["assumptions"] = v.assumptions
        return res

    # ---------------------------------------------------------------------------- approvals
    async def prepare_approval_decision(self, args: ApprovalArgs) -> dict[str, Any]:
        ctx = self.ctx
        token = await ctx.token()
        mine = await ctx.hrms.list_pending_approvals(token)  # managers act only on their own queue
        cands = mine
        if args.request_id:
            cands = [r for r in mine if r.id == args.request_id]
            if not cands:
                return {"status": "needs_clarification", "reason_codes": ["REQUEST_NOT_IN_YOUR_QUEUE"],
                        "message": "That request is not in your pending approvals.",
                        "options": [f"{r.employee_name}, {_when(r)} ({r.id})" for r in mine[:5]]}
        if args.employee_name:
            target = _norm_name(args.employee_name)
            t_parts = set(target.split())
            cands = [r for r in cands if r.employee_name and (
                target in _norm_name(r.employee_name) or t_parts & set(_norm_name(r.employee_name).split()))]
        if args.date:
            rd = resolve_date(args.date, ctx.today(), prefer_future=True)
            if rd.date:
                cands = [r for r in cands if r.start_date <= rd.date <= r.end_date] or cands
        if not args.request_id and not args.employee_name:
            cands = mine if len(mine) == 1 else []
        if not cands:
            ctx.metrics.clarifications += 1
            return {"status": "needs_clarification", "reason_codes": ["REQUEST_NOT_FOUND"],
                    "message": "Which request? Pending: " + ("; ".join(
                        f"{r.employee_name} {r.leave_type_name} {_when(r)}" for r in mine[:5]) or "none")}
        if len(cands) > 1:
            ctx.metrics.clarifications += 1
            return {"status": "needs_clarification", "reason_codes": ["MULTIPLE_MATCHES"],
                    "message": "More than one request matches. Ask which one.",
                    "options": [f"{r.employee_name}, {r.leave_type_name}, {_when(r)} ({r.id})" for r in cands[:5]]}
        r = cands[0]
        if r.employee_id and r.employee_id == ctx.user.employee_id:
            ctx.metrics.out_of_policy += 1
            return {"status": "out_of_policy", "reason_codes": ["SELF_APPROVAL"],
                    "message": "Nobody can approve their own leave; it goes to your manager."}
        if args.decision == "reject" and not (args.reason and args.reason.strip()):
            ctx.metrics.clarifications += 1
            return {"status": "needs_clarification", "reason_codes": ["REASON_REQUIRED"],
                    "message": f"What is the reason for rejecting {r.employee_name}'s leave?"}
        days = fmt_days(r.days) if r.days else ""
        verb = "Approve" if args.decision == "approve" else "Reject"
        reason_txt = f" with reason: {args.reason}" if args.decision == "reject" else ""
        readback = (f"{verb} {r.employee_name}'s {r.leave_type_name or 'leave'} for {_when(r)}"
                    f"{f' ({days})' if days else ''}{reason_txt}. Shall I go ahead?")
        kind = ActionKind.APPROVE_LEAVE if args.decision == "approve" else ActionKind.REJECT_LEAVE
        card = {"title": f"{verb} leave", "rows": [
            ["Employee", r.employee_name or ""], ["Type", r.leave_type_name or ""], ["Dates", _when(r)],
            *([["Days", days]] if days else []), *([["Reason", args.reason or ""]] if args.decision == "reject" else []),
        ]}
        pa = ctx.pending.create(kind, {"request_id": r.id, "employee_id": r.employee_id,
                                       "employee_name": r.employee_name, "reason": args.reason,
                                       "when": _when(r), "type_name": r.leave_type_name}, readback, card)
        await self._emit_confirmation(pa)
        return self._awaiting(pa)

    # ------------------------------------------------------------------------- confirmation
    async def confirm_pending_action(self, args: PendingIdArgs) -> dict[str, Any]:
        ctx = self.ctx
        auth = await ctx.pending.authorize(args.pending_action_id, session_id=ctx.session_id, user_hash=ctx.user_hash)
        if auth.decided_by:
            ctx.metrics.confirm_decisions[auth.decided_by] += 1
        if auth.classifier is not None:
            ctx.metrics.confirm_model_ms.append(auth.classifier.ms)
            if auth.classifier.error:
                ctx.metrics.confirm_model_errors += 1
                log.warning("confirm_classifier.unavailable", error=auth.classifier.error, session_id=ctx.session_id)
        if not auth.ok:
            assert auth.reason is not None
            await ctx.emit(timeline_step(f"conf-{time.monotonic_ns()}", "confirmation", "Confirmation refused",
                                         status="error" if auth.reason not in (RejectReason.USER_DECLINED,
                                                                              RejectReason.USER_CORRECTION)
                                         else "cancelled", detail=auth.reason.value))
            if auth.action and auth.action.status in (PendingStatus.CANCELLED, PendingStatus.EXPIRED):
                await ctx.emit({"type": "confirmation", "state": "closed", "pending_action_id": auth.action.id})
            return {"status": "refused", "reason_code": auth.reason.value, "say": auth.guidance,
                    **({"pending_action_id": auth.action.id} if auth.action and
                       auth.action.status == PendingStatus.AWAITING_CONFIRMATION else {})}
        assert auth.action is not None
        if auth.replay:
            return {**(auth.action.result or {}), "replayed": True}

        heard = ctx.turns.last_user_turn.text[:60] if ctx.turns.last_user_turn else ""
        how = " · understood by the AI check" if auth.decided_by == "model" else ""
        await ctx.emit(timeline_step(f"conf-{auth.action.id}", "confirmation", "User confirmed", status="ok",
                                     detail=f"{heard}{how}"))
        await ctx.emit({"type": "confirmation", "state": "executing", "pending_action_id": auth.action.id})
        try:
            result = await ctx.pending.execute(auth, self._run_action, retryable=(HRMSUnavailableError,))
        except HRMSUnavailableError:
            await ctx.emit({"type": "confirmation", "state": "awaiting", "pending_action_id": auth.action.id})
            raise
        except HRMSError as exc:
            await ctx.emit({"type": "confirmation", "state": "failed", "pending_action_id": auth.action.id,
                            "message": exc.detail})
            await ctx.emit(timeline_step(f"hrms-{auth.action.id}", "hrms_write", "HRMS rejected the request",
                                         status="error", detail=f"{exc.code}: {exc.detail}"))
            ctx.audit.append(tenant=ctx.tenant, user_hash=ctx.user_hash, session_id=ctx.session_id,
                             kind=auth.action.kind.value, status="failed", pending_action_id=auth.action.id,
                             language=ctx.language, detail={"error": exc.code})
            return {"status": "error", "error_code": exc.code, "say": f"The HR system refused: {exc.detail}"}
        await ctx.emit({"type": "confirmation", "state": "done", "pending_action_id": auth.action.id,
                        "result": result})
        return result

    async def _run_action(self, a: PendingAction) -> dict[str, Any]:
        ctx = self.ctx
        token = await ctx.token()
        started = time.perf_counter()
        notify = None
        if a.kind in (ActionKind.CHECK_IN, ActionKind.CHECK_OUT):
            body = AttendanceWrite.model_validate(a.payload["body"])
            fn = ctx.hrms.check_in if a.kind == ActionKind.CHECK_IN else ctx.hrms.check_out
            res = await fn(token, body, idempotency_key=a.idempotency_key)
            ref = res.id
            say = ("Checked in" if a.kind == ActionKind.CHECK_IN else "Checked out") + \
                  f" at {ctx.now().strftime('%I:%M %p').lstrip('0')}."
        elif a.kind == ActionKind.LEAVE_REQUEST:
            from app.hrms.models import LeaveCreate

            body_lc = LeaveCreate.model_validate(a.payload["body"])
            req = await ctx.hrms.create_leave_request(token, body_lc, idempotency_key=a.idempotency_key)
            ref = req.id
            ctx.submitted_request_ids.add(req.id)
            say = f"Leave request {req.id} submitted. It is now pending with your manager."
            notify = "Manager notified by HRMS (in-app + email)"
            ctx.bus.publish(ctx.tenant, {"type": "leave_submitted", "request_id": req.id})
        elif a.kind in (ActionKind.APPROVE_LEAVE, ActionKind.REJECT_LEAVE):
            rid = a.payload["request_id"]
            if a.kind == ActionKind.APPROVE_LEAVE:
                dec = await ctx.hrms.approve_leave(token, rid, notes=None, idempotency_key=a.idempotency_key)
            else:
                dec = await ctx.hrms.reject_leave(token, rid, rejection_reason=a.payload["reason"],
                                                  idempotency_key=a.idempotency_key)
            ref = dec.id
            say = f"{'Approved' if a.kind == ActionKind.APPROVE_LEAVE else 'Rejected'} {a.payload['employee_name']}'s leave."
            notify = "Employee notified by HRMS"
            ctx.bus.publish(ctx.tenant, {"type": "leave_decided", "request_id": rid, "status": dec.status,
                                         "employee_id": a.payload.get("employee_id")})
        elif a.kind == ActionKind.CANCEL_LEAVE:
            req = await ctx.hrms.cancel_leave_request(token, a.payload["request_id"], idempotency_key=a.idempotency_key)
            ref = req.id
            say = f"Leave request {req.id} withdrawn."
            ctx.bus.publish(ctx.tenant, {"type": "leave_withdrawn", "request_id": req.id})
        else:  # pragma: no cover - exhaustive
            raise ValueError(a.kind)
        ms = (time.perf_counter() - started) * 1000
        ctx.metrics.successful_writes += 1
        ctx.audit.append(tenant=ctx.tenant, user_hash=ctx.user_hash, session_id=ctx.session_id, kind=a.kind.value,
                         status="executed", pending_action_id=a.id, hrms_ref=ref, latency_ms=round(ms, 1),
                         language=ctx.language, confirmed_by=a.confirmed_by,
                         detail={"summary": a.readback.replace(" Shall I go ahead?", "")})
        await ctx.emit(timeline_step(f"hrms-{a.id}", "hrms_write", "Written to HRMS", status="ok", ms=ms,
                                     detail=f"{a.kind.value} · ref {ref}"))
        if notify:
            await ctx.emit(timeline_step(f"notify-{a.id}", "notification", notify, status="ok"))
        return {"status": "done", "hrms_ref": ref, "say": say}

    async def cancel_pending_action(self, args: PendingIdArgs) -> dict[str, Any]:
        a = self.ctx.pending.cancel(args.pending_action_id) or self.ctx.pending.awaiting()
        if a is not None and a.status == PendingStatus.AWAITING_CONFIRMATION:
            self.ctx.pending.cancel(a.id)
        if a is None:
            return {"status": "ok", "say": "Nothing was pending."}
        await self.ctx.emit({"type": "confirmation", "state": "closed", "pending_action_id": a.id})
        await self.ctx.emit(timeline_step(f"cancel-{a.id}", "confirmation", "Cancelled by user", status="cancelled"))
        return {"status": "cancelled", "say": "Cancelled. Nothing was submitted."}

    async def undo_last_action(self, _: NoArgs) -> dict[str, Any]:
        ctx = self.ctx
        last = ctx.pending.last_executed((ActionKind.LEAVE_REQUEST,))
        if last is None or not last.result:
            return {"status": "out_of_policy", "reason_codes": ["NOTHING_TO_UNDO"],
                    "message": "There is no leave request from this conversation to undo.",
                    "alternatives": ["escalate to HR"]}
        if not ctx.hrms.supports_cancel:
            return {"status": "out_of_policy", "reason_codes": ["UNDO_NOT_SUPPORTED"],
                    "message": "The HR system does not allow withdrawing requests by voice.",
                    "alternatives": ["ask your manager to reject it", "escalate to HR"]}
        rid = str(last.result.get("hrms_ref"))
        token = await ctx.token()
        mine = {r.id: r for r in await ctx.hrms.list_my_leave_requests(token, since=None)}
        req = mine.get(rid)
        if req is None or req.status != "PENDING":
            state = req.status.lower() if req else "not found"
            return {"status": "out_of_policy", "reason_codes": ["NOT_PENDING"],
                    "message": f"Request {rid} is already {state}, so it cannot be withdrawn by voice.",
                    "alternatives": ["escalate to HR"]}
        readback = f"Withdraw your {req.leave_type_name} request for {_when(req)} ({rid}). Shall I go ahead?"
        pa = ctx.pending.create(ActionKind.CANCEL_LEAVE, {"request_id": rid}, readback,
                                {"title": "Withdraw leave", "rows": [["Request", rid], ["Dates", _when(req)]]})
        await self._emit_confirmation(pa)
        return self._awaiting(pa)

    # --------------------------------------------------------------------------- escalation
    async def escalate_to_hr(self, args: EscalateArgs) -> dict[str, Any]:
        ctx = self.ctx
        ctx.metrics.escalations += 1
        rec = ctx.audit.append(tenant=ctx.tenant, user_hash=ctx.user_hash, session_id=ctx.session_id,
                               kind="escalation", status="escalated", language=ctx.language,
                               detail={"category": args.category, "summary": args.summary[:500]})
        await ctx.emit(timeline_step(f"esc-{rec.id}", "escalation", "Escalated to HR", status="ok",
                                     detail=f"{args.category} · {rec.id}"))
        ctx.bus.publish(ctx.tenant, {"type": "escalation", "id": rec.id, "category": args.category})
        return {"status": "escalated", "ticket": rec.id,
                "say": f"I have passed this to HR (ticket {rec.id}). An HR officer will follow up with you."}

    # ------------------------------------------------------------------------------ helpers
    def _awaiting(self, pa: PendingAction) -> dict[str, Any]:
        return {"status": "awaiting_confirmation", "pending_action_id": pa.id, "readback": pa.readback,
                "say": "Speak the readback in the user's language, keep dates and numbers exact, then wait for yes/no."}

    async def _emit_confirmation(self, pa: PendingAction) -> None:
        await self.ctx.emit({"type": "confirmation", "state": "awaiting", **pa.public()})
        await self.ctx.emit(timeline_step(f"rb-{pa.id}", "confirmation", "Read-back: waiting for yes",
                                          status="waiting", detail=pa.readback))


_TOOL_TITLES = {
    "get_my_attendance_status": "Attendance status", "get_my_leave_balances": "Leave balances",
    "get_leave_types": "Leave types", "get_my_leave_requests": "My leave requests",
    "get_leave_policy": "Policy lookup (grounded)", "list_pending_approvals": "Pending approvals",
    "prepare_check_in": "Prepare check-in", "prepare_check_out": "Prepare check-out",
    "prepare_leave_request": "Validate leave request", "prepare_approval_decision": "Prepare approval decision",
    "confirm_pending_action": "Execute confirmed action", "cancel_pending_action": "Cancel pending action",
    "undo_last_action": "Undo last action", "escalate_to_hr": "Escalate to HR",
}


def _timeline_detail(name: str, result: dict[str, Any]) -> str:
    st = result.get("status")
    if st == "error":
        return str(result.get("error_code", ""))
    if st in ("out_of_policy", "needs_clarification"):
        return ", ".join(result.get("reason_codes", []))
    if st == "refused":
        return str(result.get("reason_code", ""))
    if name == "get_leave_policy":
        return f"source: {result.get('source')}"
    if st == "done":
        return f"ref {result.get('hrms_ref')}"
    return str(st or "")
