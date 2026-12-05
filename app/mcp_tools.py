import asyncio
import random

from opentelemetry.propagate import extract

from app import dlp, telemetry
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

TOOL_LATENCY_RANGE_MS = (10, 50)


async def run_tool(
    tool_name: str,
    *,
    profile: AgentProfile,
    prompt: str,
    headers: dict[str, str],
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

        latency_ms = random.uniform(*TOOL_LATENCY_RANGE_MS)
        await asyncio.sleep(latency_ms / 1000)

        record = dlp.build_log_record(
            severity="INFO",
            message=f"mcp tool call prompt={prompt}",
            agent_id=profile.agent_id,
            team_id=profile.team_id,
            tool_name=tool_name,
            trace_id=trace_id,
            span_id=span_id,
        )
        telemetry.emit_log(record)

    result = {
        "tool": tool_name,
        "status": "success",
        "latency_ms": round(latency_ms, 2),
        "result": TOOL_CATALOG[tool_name],
        "trace_id": trace_id,
        "span_id": span_id,
    }
    return result, record
