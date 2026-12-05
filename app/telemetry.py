import json
import logging

from fastapi import FastAPI
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.propagate import set_global_textmap
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

SERVICE_NAME = "agen-simulator"

span_exporter = InMemorySpanExporter()
tracer_provider = TracerProvider(
    resource=Resource.create({"service.name": SERVICE_NAME})
)
tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
tracer = tracer_provider.get_tracer(SERVICE_NAME)

# Propagación W3C TraceContext explícita: extract/inject de `traceparent`.
set_global_textmap(TraceContextTextMapPropagator())

mcp_logger = logging.getLogger(f"{SERVICE_NAME}.mcp")
mcp_logger.setLevel(logging.INFO)
mcp_logger.propagate = False
if not mcp_logger.handlers:
    mcp_logger.addHandler(logging.StreamHandler())


def emit_log(record: dict[str, object]) -> None:
    """Emite el registro como una línea JSON (jsonPayload)."""
    mcp_logger.info(json.dumps(record))


def instrument(app: FastAPI) -> None:
    FastAPIInstrumentor.instrument_app(app, tracer_provider=tracer_provider)
