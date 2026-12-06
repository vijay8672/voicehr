"""OpenTelemetry tracing for voice conversations.

Span tree, following the conversation → turn → step shape that LiveKit and Pipecat expose:

    voice.session                  one per WebSocket session (role, model, region, outcome metrics)
      live.connect                 each (re)connect to Gemini Live
      voice.turn                   one per user turn (spoken, typed or tapped) plus the greeting
        tool.<name>                each function call the model made in that turn
          policy.search            Vertex AI Search grounding, when used

Turn spans carry the latency story as attributes and events: ``user_speech_end`` (server VAD),
``first_audio`` (``voice.ttfa_ms``, server-side) and ``client_heard`` (``voice.client_ttfa_ms``, measured in
the browser from the end of the user's speech to the answer leaving the speaker).

Privacy: spans never carry transcripts, names, employee IDs or tokens. Users appear only as the salted
hash already used in logs.

Exporters: ``TRACE_EXPORTER=gcp`` sends to Cloud Trace with a batch processor (off the request path),
``console`` prints spans, ``none`` (default) installs nothing, so the OpenTelemetry API stays a no-op.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog
from opentelemetry import trace

if TYPE_CHECKING:
    from opentelemetry.sdk.trace.export import SpanExporter

    from app.config import Settings

log = structlog.get_logger(__name__)

TRACER_NAME = "voicehr"
_provider: Any = None


def tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME)


def setup_tracing(settings: Settings, exporter: SpanExporter | None = None) -> None:
    """Install the SDK once per process. ``exporter`` overrides the setting (tests use an in-memory one)."""
    global _provider
    if _provider is not None or (exporter is None and settings.trace_exporter == "none"):
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    resource = Resource.create({"service.name": "voicehr-backend", "service.version": "1.0.0",
                                "deployment.environment": settings.env})
    provider = TracerProvider(resource=resource, sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_ratio)))
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    elif settings.trace_exporter == "gcp":
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

        provider.add_span_processor(BatchSpanProcessor(
            CloudTraceSpanExporter(project_id=settings.google_cloud_project or None)))
    else:
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter

        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    trace.set_tracer_provider(provider)
    _provider = provider
    log.info("tracing.enabled", exporter="custom" if exporter is not None else settings.trace_exporter,
             sample_ratio=settings.trace_sample_ratio)


def shutdown_tracing() -> None:
    """Flush pending spans (Cloud Run gives about 10 s after SIGTERM)."""
    if _provider is not None:
        _provider.shutdown()
