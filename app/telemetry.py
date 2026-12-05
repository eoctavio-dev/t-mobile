import logging
from collections.abc import Set as AbstractSet

from fastapi import FastAPI
from opentelemetry.context import Context, get_current
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.propagate import set_global_textmap
from opentelemetry.propagators.textmap import (
    CarrierT,
    Getter,
    Setter,
    TextMapPropagator,
    default_getter,
    default_setter,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

SERVICE_NAME = "agen-simulator"

span_exporter = InMemorySpanExporter()
tracer_provider = TracerProvider(
    resource=Resource.create({"service.name": SERVICE_NAME})
)
tracer_provider.add_span_processor(SimpleSpanProcessor(span_exporter))
tracer = tracer_provider.get_tracer(SERVICE_NAME)


class NoPropagation(TextMapPropagator):
    """Comportamiento base a diagnosticar: no hay extract/inject de `traceparent`.

    Cada request entrante abre una traza nueva, aislada de la cabecera recibida.
    """

    def extract(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        getter: Getter = default_getter,
    ) -> Context:
        return context if context is not None else get_current()

    def inject(
        self,
        carrier: CarrierT,
        context: Context | None = None,
        setter: Setter = default_setter,
    ) -> None:
        return None

    @property
    def fields(self) -> AbstractSet[str]:
        return set()


set_global_textmap(NoPropagation())

mcp_logger = logging.getLogger(f"{SERVICE_NAME}.mcp")
mcp_logger.setLevel(logging.INFO)
mcp_logger.propagate = False
if not mcp_logger.handlers:
    mcp_logger.addHandler(logging.StreamHandler())


def instrument(app: FastAPI) -> None:
    FastAPIInstrumentor.instrument_app(app, tracer_provider=tracer_provider)
