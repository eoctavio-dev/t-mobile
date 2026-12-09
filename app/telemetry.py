import json
import logging
import os

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.propagate import set_global_textmap
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace import Span
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import Scope

from app import logging_gcp, settings

SERVICE_NAME = settings.otel_service_name()
LOGGER_NAME = "agen-simulator.mcp"

fallback_logger = logging.getLogger(f"{SERVICE_NAME}.telemetry")


class StrategyBatchSpanProcessor(BatchSpanProcessor):
    def on_end(self, span: ReadableSpan) -> None:
        if span.attributes and span.attributes.get("otel.strategy") == "broken_otel":
            return
        super().on_end(span)


def _strategy_hook(span: Span, scope: Scope, *args: object) -> None:
    if span and span.is_recording():
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        strategy = headers.get(b"x-otel-strategy")
        if strategy is None and headers.get(b"x-arch-pattern") == b"broken_otel":
            strategy = b"broken_otel"
        if strategy:
            span.set_attribute("otel.strategy", strategy.decode("latin-1"))


def build_tracer_provider(
    backend: str, project_id: str, service_name: str
) -> tuple[TracerProvider, InMemorySpanExporter]:
    """Factory del backend de trazas.

    Devuelve (provider, exporter en memoria). El exporter en memoria solo recibe
    spans con backend `memory` (o tras el fallback si GCP no está disponible).
    """
    memory_exporter = InMemorySpanExporter()
    resource = Resource.create({"service.name": service_name})
    if settings.enable_otel_collector():
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        provider = TracerProvider(resource=resource)
        provider.add_span_processor(
            StrategyBatchSpanProcessor(
                OTLPSpanExporter(
                    endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
                    or "http://127.0.0.1:4318/v1/traces"
                )
            )
        )
        return provider, memory_exporter
    if backend == "gcp" and not settings.enable_cloud_trace():
        fallback_logger.warning(
            "Cloud Trace export disabled by ENABLE_CLOUD_TRACE; using memory"
        )
    elif backend == "gcp":
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
            from opentelemetry.resourcedetector.gcp_resource_detector import (
                GoogleCloudResourceDetector,
            )

            gcp_resource = GoogleCloudResourceDetector(raise_on_error=False).detect()
            provider = TracerProvider(resource=resource.merge(gcp_resource))
            provider.add_span_processor(
                BatchSpanProcessor(CloudTraceSpanExporter(project_id=project_id))
            )
            return provider, memory_exporter
        except Exception as error:  # noqa: BLE001 - sin credenciales ADC u otro fallo de init
            fallback_logger.warning(
                "GCP trace backend unavailable (%s); falling back to memory", error
            )
    provider = TracerProvider(resource=resource)
    provider.add_span_processor(SimpleSpanProcessor(memory_exporter))
    return provider, memory_exporter


tracer_provider, span_exporter = build_tracer_provider(
    settings.telemetry_backend(), settings.gcp_project_id(), SERVICE_NAME
)
tracer = tracer_provider.get_tracer(SERVICE_NAME)

# Propagación W3C TraceContext explícita: extract/inject de `traceparent`.
set_global_textmap(TraceContextTextMapPropagator())

mcp_logger = logging.getLogger(LOGGER_NAME)
mcp_logger.setLevel(logging.INFO)
mcp_logger.propagate = False
if not mcp_logger.handlers:
    mcp_logger.addHandler(logging_gcp.build_handler())


def emit_log(record: dict[str, object]) -> None:
    """Emite el registro como una línea JSON en stdout (jsonPayload)."""
    from app import governance_views

    governance_views.capture(record)
    severity = str(record.get("severity", "INFO")).upper()
    level = getattr(logging, severity, logging.INFO)
    mcp_logger.log(
        level if isinstance(level, int) else logging.INFO, json.dumps(record)
    )


def instrument(app: FastAPI) -> None:
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=tracer_provider,
        server_request_hook=_strategy_hook,
        client_request_hook=_strategy_hook,
        client_response_hook=_strategy_hook,
    )
