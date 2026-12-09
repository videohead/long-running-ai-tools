from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator

from opentelemetry import propagate, trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

_provider: TracerProvider | None = None


def configure_telemetry() -> None:
    global _provider
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not endpoint or _provider is not None:
        return
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    _provider = TracerProvider(
        resource=Resource.create({"service.name": "agent-framework-service"})
    )
    _provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces"))
    )
    trace.set_tracer_provider(_provider)


def extracted_context(headers: dict[str, str]):
    return propagate.extract(headers)


@contextmanager
def start_span(
    name: str,
    *,
    attributes: dict[str, Any] | None = None,
    context=None,
) -> Iterator[Any]:
    tracer = trace.get_tracer("agent-framework-service")
    with tracer.start_as_current_span(
        name,
        attributes=attributes,
        context=context,
    ) as span:
        yield span


def shutdown_telemetry() -> None:
    if _provider is not None:
        _provider.shutdown()