"""Métricas OpenTelemetry en memoria y resumen por patrón arquitectónico."""

import logging
from collections import defaultdict

from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    HistogramDataPoint,
    InMemoryMetricReader,
    NumberDataPoint,
)
from opentelemetry.sdk.resources import Resource

from app import settings

SERVICE_NAME = settings.otel_service_name()
BUCKET_BOUNDS_MS = [
    5, 10, 25, 50, 75, 100, 150, 200, 250, 300, 400, 500, 750, 1000, 2500,
]  # fmt: skip
LOSS_REASONS = ("broken_trace_context", "unstructured_log", "mcp_access_denied")

reader: InMemoryMetricReader
duration_histogram = None
requests_counter = None
loss_counter = None
inflight_counter = None
tool_histogram = None


logger = logging.getLogger(f"{SERVICE_NAME}.metrics")


def build_meter_provider(
    backend: str, project_id: str, memory_reader: InMemoryMetricReader
) -> MeterProvider:
    """Factory del backend de métricas.

    El lector en memoria siempre está presente (alimenta /metrics/summary); con
    `gcp` y ENABLE_CLOUD_MONITORING=true se añade el exportador periódico.
    """
    resource = Resource.create({"service.name": SERVICE_NAME})
    readers: list = [memory_reader]
    if backend == "gcp" and settings.enable_cloud_monitoring():
        try:
            from opentelemetry.exporter.cloud_monitoring import (
                CloudMonitoringMetricsExporter,
            )
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            readers.append(
                PeriodicExportingMetricReader(
                    CloudMonitoringMetricsExporter(project_id=project_id)
                )
            )
        except Exception as error:  # noqa: BLE001 - sin credenciales ADC u otro fallo de init
            logger.warning(
                "GCP metrics backend unavailable (%s); falling back to memory", error
            )
    return MeterProvider(resource=resource, metric_readers=readers)


def configure() -> None:
    """(Re)crea el MeterProvider y los instrumentos; también sirve para reiniciar."""
    global reader, duration_histogram, requests_counter, loss_counter
    global inflight_counter, tool_histogram
    reader = InMemoryMetricReader()
    provider = build_meter_provider(
        settings.telemetry_backend(), settings.gcp_project_id(), reader
    )
    meter = provider.get_meter(SERVICE_NAME)
    # Etiquetas de baja cardinalidad: nunca agent_id ni test_request_id.
    duration_histogram = meter.create_histogram(
        "agent.request.duration_ms",
        unit="ms",
        explicit_bucket_boundaries_advisory=BUCKET_BOUNDS_MS,
    )
    requests_counter = meter.create_counter("agent.requests.total")
    loss_counter = meter.create_counter("agent.telemetry.loss_total")
    inflight_counter = meter.create_up_down_counter("agent.inflight.requests")
    tool_histogram = meter.create_histogram(
        "agent.mcp.tool.duration_ms",
        unit="ms",
        explicit_bucket_boundaries_advisory=BUCKET_BOUNDS_MS,
    )


def status_class(http_status: int) -> str:
    return f"{http_status // 100}xx"


def record_request(
    *, team_id: str, arch_pattern: str, http_status: int, duration_ms: float
) -> None:
    duration_histogram.record(
        duration_ms,
        {
            "team_id": team_id,
            "arch_pattern": arch_pattern,
            "status_class": status_class(http_status),
        },
    )
    requests_counter.add(
        1,
        {
            "team_id": team_id,
            "arch_pattern": arch_pattern,
            "http_status": http_status,
        },
    )


def record_tool(
    *, tool_name: str, arch_pattern: str, latency_ms: float, had_spike: bool
) -> None:
    tool_histogram.record(
        latency_ms,
        {"tool_name": tool_name, "arch_pattern": arch_pattern, "had_spike": had_spike},
    )


def record_loss(*, team_id: str, arch_pattern: str, reason: str) -> None:
    loss_counter.add(
        1, {"team_id": team_id, "arch_pattern": arch_pattern, "reason": reason}
    )


def inflight(arch_pattern: str, delta: int) -> None:
    inflight_counter.add(delta, {"arch_pattern": arch_pattern})


def percentile(bounds: list[float], counts: list[int], q: float) -> float:
    """Percentil por interpolación lineal dentro del bucket que lo contiene."""
    total = sum(counts)
    if total == 0:
        return 0.0
    rank = q * total
    cumulative = 0
    for index, count in enumerate(counts):
        if count and cumulative + count >= rank:
            lower = bounds[index - 1] if index > 0 else 0.0
            if index >= len(bounds):  # bucket de desborde: sin límite superior
                return float(bounds[-1])
            upper = bounds[index]
            return lower + (upper - lower) * (rank - cumulative) / count
        cumulative += count
    return float(bounds[-1])


def _points(metric_name: str) -> list:
    data = reader.get_metrics_data()
    if data is None:
        return []
    return [
        point
        for resource_metrics in data.resource_metrics
        for scope_metrics in resource_metrics.scope_metrics
        for metric in scope_metrics.metrics
        if metric.name == metric_name
        for point in metric.data.data_points
    ]


def summary() -> dict[str, dict[str, object]]:
    patterns: dict[str, dict[str, object]] = defaultdict(
        lambda: {
            "total_requests": 0,
            "errors": 0,
            "telemetry_loss": {reason: 0 for reason in LOSS_REASONS},
            "inflight": 0,
            "tools": {},
        }
    )
    buckets: dict[str, list[int]] = {}

    for point in _points("agent.requests.total"):
        assert isinstance(point, NumberDataPoint)
        entry = patterns[str(point.attributes["arch_pattern"])]
        entry["total_requests"] += int(point.value)
        if int(point.attributes["http_status"]) >= 400:
            entry["errors"] += int(point.value)

    for point in _points("agent.telemetry.loss_total"):
        entry = patterns[str(point.attributes["arch_pattern"])]
        entry["telemetry_loss"][str(point.attributes["reason"])] += int(point.value)

    for point in _points("agent.inflight.requests"):
        patterns[str(point.attributes["arch_pattern"])]["inflight"] += int(point.value)

    for point in _points("agent.request.duration_ms"):
        assert isinstance(point, HistogramDataPoint)
        pattern = str(point.attributes["arch_pattern"])
        merged = buckets.setdefault(pattern, [0] * len(point.bucket_counts))
        for index, count in enumerate(point.bucket_counts):
            merged[index] += count

    tool_buckets: dict[tuple[str, str], list[int]] = {}
    for point in _points("agent.mcp.tool.duration_ms"):
        pattern = str(point.attributes["arch_pattern"])
        tool = str(point.attributes["tool_name"])
        merged = tool_buckets.setdefault(
            (pattern, tool), [0] * len(point.bucket_counts)
        )
        for index, count in enumerate(point.bucket_counts):
            merged[index] += count
        stats = patterns[pattern]["tools"].setdefault(tool, {"calls": 0, "spikes": 0})
        stats["calls"] += point.count
        if point.attributes["had_spike"]:
            stats["spikes"] += point.count
    for (pattern, tool), counts in tool_buckets.items():
        patterns[pattern]["tools"][tool]["p95_ms"] = round(
            percentile(BUCKET_BOUNDS_MS, counts, 0.95), 2
        )

    for pattern, entry in patterns.items():
        counts = buckets.get(pattern, [0] * (len(BUCKET_BOUNDS_MS) + 1))
        entry["loss_total"] = sum(entry["telemetry_loss"].values())
        for label, q in (("p50_ms", 0.5), ("p95_ms", 0.95), ("p99_ms", 0.99)):
            entry[label] = round(percentile(BUCKET_BOUNDS_MS, counts, q), 2)
    return dict(patterns)


configure()
