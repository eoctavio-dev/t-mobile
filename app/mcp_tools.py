import asyncio
import random
from dataclasses import dataclass

from opentelemetry.propagate import extract

from app import dlp, metrics, telemetry
from app.model import AgentProfile

TOOL_CATALOG: dict[str, dict[str, object]] = {
    "network_diagnostics": {"hops": 7, "packet_loss_pct": 0.4, "verdict": "degraded"},
    "capacity_report": {"cells_checked": 42, "utilization_pct": 71},
    "threat_intel": {"indicators_matched": 3, "severity": "medium"},
    "log_query": {"events_scanned": 1280, "anomalies": 2},
    "billing_lookup": {"open_invoices": 1, "balance_usd": 54.2},
    "fraud_score": {"score": 0.12, "decision": "approve"},
    "ticket_search": {"tickets_found": 4, "oldest_days": 6},
    "knowledge_base_search": {"articles_found": 5, "top_match": "KB-1024"},
}


@dataclass(frozen=True)
class ToolLatencyProfile:
    base_ms: float
    jitter_ms: float
    spike_probability: float
    spike_multiplier: float


# Latencia estocástica por herramienta: base ± jitter, con picos ocasionales.
TOOL_LATENCY: dict[str, ToolLatencyProfile] = {
    "network_diagnostics": ToolLatencyProfile(35, 15, 0.10, 5),
    "capacity_report": ToolLatencyProfile(30, 10, 0.05, 4),
    "threat_intel": ToolLatencyProfile(40, 10, 0.12, 5),
    "log_query": ToolLatencyProfile(30, 15, 0.08, 4),
    "billing_lookup": ToolLatencyProfile(25, 10, 0.06, 4),
    "fraud_score": ToolLatencyProfile(30, 15, 0.10, 5),
    "ticket_search": ToolLatencyProfile(20, 10, 0.05, 4),
    "knowledge_base_search": ToolLatencyProfile(25, 10, 0.05, 4),
}


def sample_latency(tool_name: str) -> tuple[float, bool]:
    """Devuelve (latencia_ms, hubo_pico) para la herramienta."""
    profile = TOOL_LATENCY[tool_name]
    latency = profile.base_ms + random.uniform(-profile.jitter_ms, profile.jitter_ms)
    had_spike = random.random() < profile.spike_probability
    if had_spike:
        latency *= profile.spike_multiplier
    return max(latency, 1.0), had_spike


async def run_tool(
    tool_name: str,
    *,
    profile: AgentProfile,
    prompt: str,
    headers: dict[str, str],
    structured_logs: bool = True,
    arch_pattern: str = "unspecified",
    logging_strategy: str | None = None,
    otel_strategy: str | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Simula una llamada MCP; devuelve (resultado, registro de log emitido).

    Del lado de la herramienta el contexto se reconstruye solo desde `headers`,
    como ocurriría al cruzar el límite de proceso.
    """
    if tool_name not in TOOL_CATALOG:
        raise KeyError(f"Unknown MCP tool '{tool_name}'")

    parent = extract(headers)
    with telemetry.tracer.start_as_current_span(
        f"mcp.tool.{tool_name}", context=parent
    ) as span:
        span_context = span.get_span_context()
        trace_id = format(span_context.trace_id, "032x")
        span_id = format(span_context.span_id, "016x")

        latency_ms, had_spike = sample_latency(tool_name)
        span.set_attribute("mcp.tool.had_spike", had_spike)
        await asyncio.sleep(latency_ms / 1000)

        record = dlp.build_log_record(
            severity="INFO",
            message=f"mcp tool call prompt={prompt}",
            agent_id=profile.agent_id,
            team_id=profile.team_id,
            tool_name=tool_name,
            trace_id=trace_id,
            span_id=span_id,
            logging_strategy=logging_strategy,
            otel_strategy=otel_strategy,
            mcp_had_spike=had_spike,
        )
        if not structured_logs:
            record = dlp.strip_correlation(record)
        telemetry.emit_log(record)

    metrics.record_tool(
        tool_name=tool_name,
        arch_pattern=arch_pattern,
        latency_ms=latency_ms,
        had_spike=had_spike,
    )
    result = {
        "tool": tool_name,
        "status": "success",
        "latency_ms": round(latency_ms, 2),
        "had_spike": had_spike,
        "result": TOOL_CATALOG[tool_name],
        "trace_id": trace_id,
        "span_id": span_id,
    }
    return result, record
