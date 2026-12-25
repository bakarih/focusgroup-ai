"""LangSmith tracing inside the Critic process (ADR-0007).

app.tracing decides whether tracing is on. This module is the Critic's half:
Pydantic AI emits OpenTelemetry spans (the agent run, each model call, each
retry), and LangSmith's span processor ships them to the operator's project.

The Critic gets its own TracerProvider. Nothing here sets the global one, so
an operator who already runs OpenTelemetry keeps their setup.
"""

import logging
import os
from collections.abc import Mapping
from typing import Any

from app.tracing import TracingStatus

logger = logging.getLogger(__name__)

PACKAGES = "opentelemetry-sdk opentelemetry-exporter-otlp-proto-http"


def critic_instrumentation(
    status: TracingStatus,
    *,
    environ: Mapping[str, str] | None = None,
    span_processor: type | None = None,
) -> Any | None:
    """Pydantic AI InstrumentationSettings bound for LangSmith, or None when tracing is off.

    Never raises: if the OpenTelemetry packages are missing or setup fails, the
    Critic runs untraced. `span_processor` replaces BatchSpanProcessor (tests).
    """
    if not status.enabled:
        return None
    environ = os.environ if environ is None else environ
    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
    except ImportError:
        logger.warning(
            "critic: tracing is on but OpenTelemetry isn't installed (pip install %s); "
            "the Critic will run untraced.", PACKAGES,
        )
        return None
    try:
        from langsmith.integrations.otel.processor import OtelSpanProcessor
        from pydantic_ai.models.instrumented import InstrumentationSettings

        processor = OtelSpanProcessor(
            api_key=environ.get("LANGSMITH_API_KEY"), project=status.project, SpanProcessor=span_processor
        )
        processor.set_metadata({"agent": "critic"})  # the same key the Moderator's and the SDK's traces carry
        # The provider flushes its queue at interpreter exit, so a clean shutdown loses nothing.
        provider = TracerProvider(resource=Resource.create({"service.name": "focusgroup-critic"}))
        provider.add_span_processor(processor)  # type: ignore[arg-type]  # LangSmith's processor has the methods but not the base class
        return InstrumentationSettings(tracer_provider=provider)
    except Exception:
        logger.warning("critic: tracing setup failed; the Critic will run untraced.", exc_info=True)
        return None
