"""MCP tool catalog and execution shared with the local adapter."""

import json

from opentelemetry import trace
from opentelemetry.propagate import inject

from app import dlp, mcp_tools, settings, telemetry
from app.model import AgentProfile


def list_tools() -> list[dict[str, object]]:
    return [
        {
            "name": name,
            "inputSchema": {
                "type": "object",
                "properties": {"prompt": {"type": "string"}},
            },
        }
        for name in mcp_tools.TOOL_CATALOG
    ]


async def call_tool(
    name: str, arguments: dict[str, object], metadata: dict[str, object]
) -> dict[str, object]:
    profile = AgentProfile(
        agent_id=str(metadata.get("agent_id", "anonymous")),
        team_id=str(metadata.get("team_id", "unknown")),
        project_id=settings.gcp_project_id(),
        model_provider="mock",
        base_latency_ms=1,
        allowed_tools=[name],
    )
    headers: dict[str, str] = {}
    inject(headers)
    prompt = json.dumps(arguments, ensure_ascii=False)
    logging_strategy = metadata.get("logging_strategy")
    otel_strategy = metadata.get("otel_strategy")
    logging_strategy = logging_strategy if isinstance(logging_strategy, str) else None
    otel_strategy = otel_strategy if isinstance(otel_strategy, str) else None
    result, record = await mcp_tools.LocalMCPClient().run_tool(
        name,
        profile=profile,
        prompt=prompt,
        headers=headers,
        structured_logs=bool(metadata.get("structured_logs", True)),
        arch_pattern=str(metadata.get("arch_pattern", "unspecified")),
        logging_strategy=logging_strategy,
        otel_strategy=otel_strategy,
    )
    span_context = trace.get_current_span().get_span_context()
    trace_id = format(span_context.trace_id, "032x")
    span_id = format(span_context.span_id, "016x")
    rpc_log = dlp.build_log_record(
        severity="INFO",
        message=f"mcp rpc tools/call arguments={prompt}",
        agent_id=profile.agent_id,
        team_id=profile.team_id,
        tool_name=name,
        trace_id=trace_id,
        span_id=span_id,
        logging_strategy=logging_strategy,
        otel_strategy=otel_strategy,
        mcp_had_spike=bool(result["had_spike"]),
    )
    if not metadata.get("structured_logs", True):
        rpc_log = dlp.strip_correlation(rpc_log)
    if not settings.scale_mode():
        telemetry.emit_log(rpc_log)
    return {
        "content": [{"type": "text", "text": json.dumps(result["result"])}],
        "isError": False,
        "tool_result": result,
        "log_payload": record,
        "mcp_trace_id": trace_id,
        "mcp_span_id": span_id,
    }
