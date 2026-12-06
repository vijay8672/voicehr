"""Grounded HR policy answers.

Primary: **Vertex AI Search** (Agent Search, part of Gemini Enterprise Agent Platform) over a
datastore of HR policy documents. We query it with the Discovery Engine ``SearchService`` and return
extractive passages with citations (fast; Gemini Live phrases the answer), or optionally Search's own
Gemini-generated summary. On Vertex, the Live API cannot combine its built-in search
grounding tool with function calling, so we expose search as an ordinary function tool
(``get_leave_policy``).

Fallback: when no datastore is configured, or the search fails, we read the HRMS policy API
(``GET /leave/policies`` + holidays) and answer only from those structured facts.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import re
from typing import Any, Protocol

import structlog
from opentelemetry import trace

from app.core.calendar import spoken_date
from app.core.gcp_auth import GcpCredentials
from app.hrms.models import Holiday, LeavePolicy, PolicyAnswer
from app.observability.tracing import tracer

log = structlog.get_logger(__name__)
_CITE_MARK = re.compile(r"\s*\[\d+(?:\s*,\s*\d+)*\]")  # "[1]" / "[1, 2]" markers: citations are returned separately


class PolicySearch(Protocol):
    async def search(self, question: str) -> PolicyAnswer | None: ...


class NoPolicySearch:
    async def search(self, question: str) -> PolicyAnswer | None:
        return None


class VertexAISearchPolicy:
    """Discovery Engine search over the HR policy datastore.

    ``mode="extractive"`` (default, ~0.5 s): returns the best extractive answer and segment from the top
    documents; Gemini Live phrases the spoken answer from those passages. ``mode="summary"`` asks Vertex AI
    Search for a Gemini-generated summary with citations, which reads well but adds 3-5 s to a voice turn.
    """

    def __init__(self, serving_config: str, location: str = "global", mode: str = "extractive",
                 credentials: GcpCredentials | None = None) -> None:
        from google.api_core.client_options import ClientOptions
        from google.cloud import discoveryengine_v1 as de

        self._de = de
        self._opts = ClientOptions(api_endpoint=f"{location}-discoveryengine.googleapis.com") if location != "global" else None
        # The gRPC aio channel binds to the event loop it is created in, and the app object is built before
        # Uvicorn's loop starts, so the client is created lazily on first use, inside the serving loop.
        self._client: Any = None
        self._serving_config = serving_config
        self._mode = mode
        # Shared credentials: left alone, the client looks them up synchronously on construction, which with
        # a local gcloud login runs the gcloud CLI and freezes the event loop (all voice streams) for seconds.
        self._credentials = credentials or GcpCredentials()

    async def _get_client(self) -> Any:
        if self._client is None:
            creds = await self._credentials.get()
            if self._client is None:
                self._client = self._de.SearchServiceAsyncClient(credentials=creds, client_options=self._opts)
        return self._client

    async def warm(self) -> None:
        """Best effort at startup, so the first policy question does not pay for client setup."""
        try:
            await self._get_client()
        except Exception as exc:  # noqa: BLE001
            log.warning("policy_search.client_unavailable", error=type(exc).__name__)

    async def _search(self, question: str) -> Any:
        client = await self._get_client()
        return await client.search(request=self._request(question))

    def _request(self, question: str) -> Any:
        cs = self._de.SearchRequest.ContentSearchSpec
        spec: dict[str, Any] = {"snippet_spec": cs.SnippetSpec(return_snippet=True)}
        if self._mode == "summary":
            spec["summary_spec"] = cs.SummarySpec(
                summary_result_count=3, include_citations=True, ignore_adversarial_query=True,
                ignore_non_summary_seeking_query=False,
                model_prompt_spec=cs.SummarySpec.ModelPromptSpec(
                    preamble=("Answer in at most two short sentences for a frontline employee, using only "
                              "the policy documents. If the documents do not answer it, say so.")),
                model_spec=cs.SummarySpec.ModelSpec(version="stable"),
            )
        else:
            spec["extractive_content_spec"] = cs.ExtractiveContentSpec(
                max_extractive_answer_count=2, max_extractive_segment_count=1)
        sr = self._de.SearchRequest
        return sr(
            serving_config=self._serving_config, query=question[:500], page_size=3,
            content_search_spec=cs(**spec),
            query_expansion_spec=sr.QueryExpansionSpec(condition=sr.QueryExpansionSpec.Condition.AUTO),
            spell_correction_spec=sr.SpellCorrectionSpec(mode=sr.SpellCorrectionSpec.Mode.AUTO),
        )

    async def search(self, question: str) -> PolicyAnswer | None:
        with tracer().start_as_current_span("policy.search", attributes={"search.mode": self._mode}) as span:
            answer = await self._search_answer(question)
            span.set_attribute("search.outcome", "hit" if answer is not None else "miss")
            if answer is not None:
                span.set_attribute("search.citations", len(answer.citations))
            return answer

    async def _search_answer(self, question: str) -> PolicyAnswer | None:
        try:
            pager = await asyncio.wait_for(self._search(question), timeout=6.0)
        except Exception as exc:  # noqa: BLE001 - grounding must never break a voice turn
            log.warning("policy_search.failed", error=type(exc).__name__)
            trace.get_current_span().set_attribute("search.error", type(exc).__name__)
            return None
        citations: list[dict[str, str]] = []
        passages: list[str] = []
        for r in list(getattr(pager, "results", []))[:2]:
            doc = r.document
            data: dict[str, Any] = dict(doc.derived_struct_data) if doc.derived_struct_data else {}
            title = str(data.get("title") or doc.id)
            citations.append({"title": title, "uri": str(data.get("link") or "")})
            passages.extend(f"[{title}] {t}" for t in extract_passages(data))
        # No matching documents is not an answer: let the caller fall back to the HRMS policy API.
        if not citations:
            return None
        if self._mode == "summary":
            summary = getattr(getattr(pager, "summary", None), "summary_text", "") or ""
            skipped = list(getattr(getattr(pager, "summary", None), "summary_skipped_reasons", []) or [])
            if not summary.strip() or skipped:
                return None
            return PolicyAnswer(answer=_CITE_MARK.sub("", summary).strip(), citations=citations, source="vertex_ai_search")
        if not passages:
            return None
        return PolicyAnswer(answer="\n".join(passages), citations=citations, source="vertex_ai_search")


_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _WS.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def extract_passages(data: dict[str, Any], segment_chars: int = 1200) -> list[str]:
    """Extractive answers first (short, on point), then one trimmed extractive segment for context."""
    out: list[str] = []
    for key, limit in (("extractive_answers", 400), ("extractive_segments", segment_chars)):
        for item in list(data.get(key) or [])[:2 if key == "extractive_answers" else 1]:
            text = _clean(str(dict(item).get("content", "")))
            if text and not any(text[:80] in o for o in out):
                out.append(text[:limit])
    return out


def policy_facts(policy: LeavePolicy, holidays: list[Holiday], today: dt.date) -> PolicyAnswer:
    """Turn the HRMS policy API response into a citable answer (the fallback path)."""
    names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    offs = ", ".join(names[d] for d in sorted(policy.weekly_off_days)) or "none"
    lines = [f"Weekly off: {offs}."]
    upcoming_bp = [b for b in policy.blackout_periods if b.end_date >= today]
    for b in upcoming_bp[:3]:
        lines.append(f"Blackout {spoken_date(b.start_date)} to {spoken_date(b.end_date)}: {b.reason}.")
    upcoming_h = sorted((h for h in holidays if h.date >= today), key=lambda h: h.date)[:4]
    if upcoming_h:
        lines.append("Upcoming holidays: " + "; ".join(f"{h.name} on {spoken_date(h.date)}" for h in upcoming_h) + ".")
    if policy.allow_past_dates:
        lines.append(f"Sick leave can be filed up to {policy.max_backdate_days} days after the absence.")
    if policy.leave_year_basis:
        lines.append(f"Leave year basis: {policy.leave_year_basis}.")
    if policy.policy_text:
        lines.append(policy.policy_text)
    return PolicyAnswer(answer=" ".join(lines), citations=[{"title": "HRMS leave policy", "uri": "/leave/policies"}],
                        source="hrms_policy_api")
