import asyncio
import random
import re
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from opentelemetry import context as otel_context
from opentelemetry.propagate import extract, inject

from app import dlp, mcp_tools, telemetry
from app.agents import AGENTS
from app.model import (
    AgentProfile,
    AgentRequest,
    AgentResponse,
    TelemetryDebug,
    ToolResult,
)

LATENCY_JITTER = 0.5
TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")

app = FastAPI()
telemetry.instrument(app)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "agen-simulator"}


@app.get("/agentes")
def list_agents() -> list[AgentProfile]:
    return list(AGENTS.values())


@app.post("/agentes/{agent_id}/invoke")
async def invoke_agent(
    agent_id: str, request: AgentRequest, http_request: Request
) -> AgentResponse:
    profile = AGENTS.get(agent_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    traceparent = http_request.headers.get("traceparent")
    match = TRACEPARENT_PATTERN.match(traceparent) if traceparent else None
    incoming_trace_id = match.group(1) if match else None

    # Sin traceparent válido se conserva el contexto activo (span de la petición).
    parent_context = extract(
        dict(http_request.headers), context=otel_context.get_current()
    )

    with telemetry.tracer.start_as_current_span(
        "agent.invoke", context=parent_context
    ) as agent_span:
        agent_context = agent_span.get_span_context()
        trace_id = format(agent_context.trace_id, "032x")
        span_id = format(agent_context.span_id, "016x")

        # Latencia dinámica: base_latency_ms ± LATENCY_JITTER
        latency_ms = profile.base_latency_ms * random.uniform(
            1 - LATENCY_JITTER, 1 + LATENCY_JITTER
        )
        started = time.perf_counter()
        await asyncio.sleep(latency_ms / 1000)
        duration_ms = (time.perf_counter() - started) * 1000

        log_payload = dlp.build_log_record(
            severity="INFO",
            message=f"agent invoked prompt={request.prompt}",
            agent_id=profile.agent_id,
            team_id=profile.team_id,
            tool_name=None,
            trace_id=trace_id,
            span_id=span_id,
        )
        telemetry.emit_log(log_payload)

        tools_executed: list[ToolResult] = []
        for tool_name in profile.allowed_tools:
            outbound_headers: dict[str, str] = {}
            inject(outbound_headers)
            result, log_payload = await mcp_tools.run_tool(
                tool_name,
                profile=profile,
                prompt=request.prompt,
                headers=outbound_headers,
            )
            tools_executed.append(ToolResult(**result))
            trace_id = str(result["trace_id"])
            span_id = str(result["span_id"])

    return AgentResponse(
        agent_id=profile.agent_id,
        team_id=profile.team_id,
        project_id=profile.project_id,
        test_request_id=request.test_request_id or str(uuid.uuid4()),
        status="success",
        simulated_response=f"[{profile.agent_id}] simulated response to: {request.prompt}",
        duration_ms=round(duration_ms, 2),
        tools_executed=tools_executed,
        telemetry_debug=TelemetryDebug(
            trace_id=trace_id,
            span_id=span_id,
            incoming_traceparent=traceparent,
            incoming_trace_id=incoming_trace_id,
            correlated=incoming_trace_id is not None and incoming_trace_id == trace_id,
            structured_log=isinstance(log_payload, dict)
            and dlp.TRACE_FIELD in log_payload
            and dlp.SPAN_FIELD in log_payload,
            log_payload=log_payload,
        ),
    )
