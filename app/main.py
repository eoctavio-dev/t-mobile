import asyncio
import os
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagate import extract, inject
from opentelemetry.trace.status import Status, StatusCode

from app import (
    architecture_report,
    auth_context,
    benchmark_runner,
    bigquery_sink,
    dlp,
    fault_injector,
    governance_views,
    mcp_tools,
    metrics,
    model_armor,
    settings,
    strategies,
    telemetry,
    ui_console,
)
from app.agent_engine import DeterministicModelAdapter
from app.agents import AGENTS, resolve_agent
from app.model import (
    AgentProfile,
    AgentRequest,
    AgentResponse,
    GatewayRequest,
    TelemetryDebug,
    ToolResult,
)

LATENCY_JITTER = 0.5
TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")

ENGINE = DeterministicModelAdapter()
app = FastAPI(lifespan=bigquery_sink.scale_lifespan)
telemetry.instrument(app)


@app.middleware("http")
async def propagate_auth_token_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    try:
        token = mcp_tools.forwarded_token(request.headers)
    except mcp_tools.InvalidMCPAuthToken:
        return JSONResponse(
            status_code=400, content={"detail": "Invalid MCP bearer token"}
        )
    reset_token = auth_context.set_forwarded_auth_token(token)
    try:
        return await call_next(request)
    finally:
        auth_context.reset_forwarded_auth_token(reset_token)


@app.get("/health")
def health() -> dict[str, str]:
    governance_views.emit_health()
    return {"status": "healthy", "service": "agen-simulator"}


@app.get("/agentes")
def list_agents() -> list[AgentProfile]:
    return list(AGENTS.values())


@app.get("/metrics/summary")
def metrics_summary() -> dict[str, dict[str, object]]:
    return metrics.summary()


@app.get("/ui", response_class=HTMLResponse)
def ui() -> HTMLResponse:
    return HTMLResponse(ui_console.HTML, headers={"Cache-Control": "no-store"})


@app.get("/governance/overview")
def governance_overview() -> dict[str, object]:
    windows = bigquery_sink.recent_windows()
    return {
        **governance_views.overview(),
        "latest_benchmark": getattr(app.state, "latest_benchmark", None),
        "latest_soak_window": windows[-1] if windows else None,
        "soak_windows": windows,
    }


@app.post("/telemetry/flush-bigquery")
def flush_bigquery(
    request: bigquery_sink.FlushRequest | None = None,
) -> dict[str, object]:
    request = request or bigquery_sink.FlushRequest()
    return bigquery_sink.flush(request)


@app.get("/reports/architecture-summary")
def architecture_summary() -> dict[str, str]:
    return {"markdown": architecture_report.generate()}


@app.get("/governance/team-view/{team_id}")
def governance_team_view(
    team_id: str, limit: int | None = Query(default=None, ge=1, le=5000)
) -> dict[str, object]:
    try:
        return governance_views.team_view(team_id, limit=limit)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Team not found") from error
    except governance_views.GovernanceUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@app.post("/benchmark/matrix")
async def benchmark_matrix(
    config: benchmark_runner.MatrixConfig | None = None,
) -> dict[str, object]:
    result = await benchmark_runner.run_matrix(
        app,
        config or benchmark_runner.MatrixConfig(),
    )
    app.state.latest_benchmark = {
        "completed_at": datetime.now(UTC).isoformat(),
        "ranking": result["ranking"],
    }
    return result


@app.post("/benchmark/scaling")
async def benchmark_scaling(
    config: benchmark_runner.ScalingConfig | None = None,
) -> dict[str, object]:
    return await benchmark_runner.run_scaling(
        app,
        config or benchmark_runner.ScalingConfig(),
    )


@app.post("/gateway/v1/invoke")
async def gateway_invoke(request: GatewayRequest, http_request: Request) -> Response:
    profile = resolve_agent(request.agent_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    fault_type = http_request.headers.get("x-lab-fault-type", "NONE")
    fault_mode = http_request.headers.get("x-fault-mode", "none")
    if (fault_type != "NONE" or fault_mode != "none") and os.getenv(
        "FAULT_INJECTION_ENABLED"
    ) != "1":
        raise HTTPException(
            status_code=400,
            detail="Fault injection requires FAULT_INJECTION_ENABLED=1",
        )
    if fault_type != "NONE" and fault_mode != "none":
        raise HTTPException(status_code=400, detail="Choose one fault injection method")
    mode = http_request.headers.get("x-model-armor-mode", "enforce").strip().lower()
    if mode not in {"enforce", "audit_only"}:
        raise HTTPException(status_code=400, detail="Invalid X-Model-Armor-Mode")

    with telemetry.tracer.start_as_current_span("model_armor.gateway") as span:
        armor_started = time.perf_counter()
        if fault_type == "ARMOR_FALSE_POSITIVE_403":
            context = span.get_span_context()
            return JSONResponse(
                status_code=403,
                content={
                    "team_id": profile.team_id,
                    "armor_verdict": "BLOCKED",
                    "verdict": "BLOCKED",
                    "rule_triggered": "injected_false_positive",
                    "stage": "input",
                    "trace_id": f"{context.trace_id:032x}",
                    "span_id": f"{context.span_id:016x}",
                    "telemetry_debug": {
                        "input_tokens": (len(request.prompt.encode("utf-8")) + 3) // 4,
                        "output_tokens": 0,
                        "token_usage_source": "estimated_utf8_bytes_div_4",
                    },
                },
            )
        input_tokens = (len(request.prompt.encode("utf-8")) + 3) // 4
        token_usage = {
            "input_tokens": input_tokens,
            "output_tokens": 0,
            "total_tokens": input_tokens,
            "token_usage_source": "estimated_utf8_bytes_div_4",
        }
        span.set_attribute("lab.gen_ai.usage.is_estimated", True)
        span.set_attribute("gen_ai.usage.input_tokens", input_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", 0)
        span.set_attribute("gen_ai.usage.total_tokens", input_tokens)
        span.set_attribute("team.id", profile.team_id)
        span.set_attribute("agent.id", profile.agent_id)
        span.set_attribute(
            "otel.strategy",
            http_request.headers.get("x-otel-strategy")
            or (
                "broken_otel"
                if http_request.headers.get("x-arch-pattern") == "broken_otel"
                else "w3c_full_otel"
            ),
        )
        span.set_attribute(
            "logging.strategy",
            http_request.headers.get("x-logging-strategy", "hybrid_log_views"),
        )
        span.set_attribute("armor.verdict", "ALLOWED")
        f_mode = http_request.headers.get("x-fault-mode", "none")
        f_rate = float(http_request.headers.get("x-fault-rate", "0.0") or 0.0)
        f_win = http_request.headers.get("x-fault-window", "30:60")
        f_seed = int(http_request.headers.get("x-fault-seed", "42") or 42)
        f_idx = int(http_request.headers.get("x-request-index", "0") or 0)
        f_mult = float(http_request.headers.get("x-rps-multiplier", "1.0") or 1.0)
        f_prog = float(http_request.headers.get("x-progress-pct", "0.0") or 0.0)
        injected = fault_injector.evaluate_layer_fault(
            seed=f_seed,
            request_index=f_idx,
            fault_mode=f_mode,
            fault_rate=f_rate,
            rps_multiplier=f_mult,
            fault_window=f_win,
            progress_pct=f_prog,
        )
        fault_meta = {
            "fault_mode": f_mode,
            "fault_layer": injected.layer if injected else "none",
            "fault_type": injected.fault_type if injected else "NONE",
            "fault_phase": injected.fault_phase if injected else "STEADY",
            "telemetry_dropped": bool(injected.dropped_telemetry)
            if injected
            else False,
            "added_latency_ms": injected.added_latency_ms if injected else 0.0,
        }
        if injected:
            span.set_attribute("fault.layer", injected.layer)
            span.set_attribute("fault.type", injected.fault_type)
            span.set_attribute("fault.phase", injected.fault_phase)
            span.set_attribute("telemetry.dropped", injected.dropped_telemetry)
            if injected.added_latency_ms > 0:
                await asyncio.sleep(injected.added_latency_ms / 1000.0)
            if injected.layer == "gateway_armor":
                ctx_f = span.get_span_context()
                return JSONResponse(
                    status_code=403,
                    content={
                        "team_id": profile.team_id,
                        "trace_id": f"{ctx_f.trace_id:032x}",
                        "span_id": f"{ctx_f.span_id:016x}",
                        "mode": mode,
                        "armor_verdict": "BLOCKED",
                        "verdict": "BLOCKED",
                        "rule_triggered": injected.fault_type,
                        "stage": "gateway_armor_fault",
                        "telemetry_debug": {**token_usage, **fault_meta},
                    },
                )
            if injected.layer == "mcp_tools":
                ctx_f = span.get_span_context()
                return JSONResponse(
                    status_code=500,
                    content={
                        "team_id": profile.team_id,
                        "trace_id": f"{ctx_f.trace_id:032x}",
                        "span_id": f"{ctx_f.span_id:016x}",
                        "mode": mode,
                        "error": injected.fault_type,
                        "telemetry_debug": {**token_usage, **fault_meta},
                    },
                )
        started = time.perf_counter()
        input_rule = model_armor.inspect_input(request.prompt)
        input_verdict = model_armor.decision(
            team_id=profile.team_id,
            mode=mode,
            stage="input",
            rule=input_rule,
            span=span,
            started=started,
        )
        token_usage["gateway_armor_ms"] = round(
            (time.perf_counter() - armor_started) * 1000, 3
        )
        context = span.get_span_context()
        metadata = {
            "team_id": profile.team_id,
            "trace_id": f"{context.trace_id:032x}",
            "span_id": f"{context.span_id:016x}",
            "mode": mode,
        }
        if input_verdict == "BLOCKED":
            context = span.get_span_context()
            return JSONResponse(
                status_code=403,
                content={
                    **metadata,
                    "span_id": f"{context.span_id:016x}",
                    "armor_verdict": "BLOCKED",
                    "verdict": "BLOCKED",
                    "rule_triggered": input_rule,
                    "stage": "input",
                    "telemetry_debug": token_usage,
                },
            )

        response = await invoke_agent(request.agent_id, request, http_request)
        body = response.model_dump(mode="json")
        output_tokens = (len(response.simulated_response.encode("utf-8")) + 3) // 4
        token_usage["output_tokens"] = output_tokens
        token_usage["total_tokens"] = input_tokens + output_tokens
        span.set_attribute("gen_ai.usage.output_tokens", output_tokens)
        span.set_attribute("gen_ai.usage.total_tokens", input_tokens + output_tokens)
        debug = body.get("telemetry_debug")
        if isinstance(debug, dict):
            debug.update(token_usage)
            debug.update(fault_meta)
            if injected and injected.dropped_telemetry:
                debug["agent_trace_id"] = "0" * 32
        else:
            body["telemetry_debug"] = {**token_usage, **fault_meta}
        started = time.perf_counter()
        output_rule = model_armor.inspect_output(body)
        output_verdict = model_armor.decision(
            team_id=profile.team_id,
            mode=mode,
            stage="output",
            rule=output_rule,
            span=span,
            started=started,
        )
        token_usage["gateway_armor_ms"] = round(
            float(token_usage["gateway_armor_ms"])
            + (time.perf_counter() - started) * 1000,
            3,
        )
        debug = body.get("telemetry_debug")
        if isinstance(debug, dict):
            debug["gateway_armor_ms"] = token_usage["gateway_armor_ms"]
        if output_verdict == "BLOCKED":
            return JSONResponse(
                status_code=403,
                content={
                    **metadata,
                    "armor_verdict": "BLOCKED",
                    "verdict": "BLOCKED",
                    "rule_triggered": output_rule,
                    "stage": "output",
                    "telemetry_debug": token_usage,
                },
            )
        verdict = (
            "FLAGGED" if "FLAGGED" in (input_verdict, output_verdict) else "ALLOWED"
        )
        return JSONResponse(
            content={
                **body,
                **metadata,
                "span_id": f"{context.span_id:016x}",
                "armor_verdict": verdict,
                "verdict": verdict,
                "rule_triggered": input_rule or output_rule,
            }
        )


@app.post("/agentes/{agent_id}/invoke")
async def invoke_agent(
    agent_id: str, request: AgentRequest, http_request: Request
) -> AgentResponse:
    profile = resolve_agent(agent_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    headers = http_request.headers
    combo = strategies.resolve(
        headers.get("x-arch-pattern"),
        headers.get("x-logging-strategy"),
        headers.get("x-otel-strategy"),
    )
    if combo is None:
        raise HTTPException(
            status_code=400,
            detail="Unknown X-Arch-Pattern/X-Logging-Strategy/X-Otel-Strategy",
        )

    started = time.perf_counter()
    status = None if settings.scale_mode() else combo.logging.admit(profile.agent_id)
    if status is not None:
        metrics.record_request(
            team_id=profile.team_id,
            arch_pattern=combo.label,
            http_status=status,
            duration_ms=(time.perf_counter() - started) * 1000,
        )
        raise HTTPException(
            status_code=status, detail=f"{combo.logging.name} saturated"
        )

    metrics.inflight(combo.label, 1)
    status = 200
    try:
        fault_type = headers.get("x-lab-fault-type", "NONE")
        if fault_type == "AGENT_COLD_START_DELAY":
            await asyncio.sleep(0.95)
        return await _execute(profile, request, http_request, combo)
    except Exception:
        status = 500
        raise
    finally:
        if not settings.scale_mode():
            combo.logging.release()
        metrics.inflight(combo.label, -1)
        metrics.record_request(
            team_id=profile.team_id,
            arch_pattern=combo.label,
            http_status=status,
            duration_ms=(time.perf_counter() - started) * 1000,
        )


async def _execute(
    profile: AgentProfile,
    request: AgentRequest,
    http_request: Request,
    combo: strategies.Combination,
) -> AgentResponse:
    traceparent = http_request.headers.get("traceparent")
    match = TRACEPARENT_PATTERN.match(traceparent) if traceparent else None
    incoming_trace_id = match.group(1) if match else None

    otel = combo.otel
    plan = ENGINE.plan(profile, request.prompt)
    # Sin traceparent válido se conserva el contexto activo (span de la petición).
    if otel.propagate_to_agent:
        parent_context = extract(
            dict(http_request.headers), context=otel_context.get_current()
        )
    else:
        parent_context = Context()  # contexto W3C perdido: el span nace como raíz
        metrics.record_loss(
            team_id=profile.team_id,
            arch_pattern=combo.label,
            reason="broken_trace_context",
        )

    # Saltos previos al agente: el contexto solo viaja si W3C está intacto.
    for hop in ("gateway.route", "model_armor.screen"):
        with telemetry.tracer.start_as_current_span(
            hop, context=parent_context
        ) as hop_span:
            hop_span.set_attribute("agent.id", profile.agent_id)
            hop_span.set_attribute("team.id", profile.team_id)
            hop_span.set_attribute("otel.strategy", otel.name)
            hop_span.set_attribute("logging.strategy", combo.logging.name)
            if otel.propagate_to_agent:
                parent_context = trace.set_span_in_context(hop_span)
            else:
                parent_context = Context()

    structured = otel.structured_logs and combo.logging.local_dlp

    with telemetry.tracer.start_as_current_span(
        "agent.invoke", context=parent_context
    ) as agent_span:
        agent_span.set_attribute("agent.id", profile.agent_id)
        agent_span.set_attribute("team.id", profile.team_id)
        agent_span.set_attribute("otel.strategy", otel.name)
        agent_span.set_attribute("logging.strategy", combo.logging.name)
        agent_context = agent_span.get_span_context()
        agent_trace_id = trace_id = format(agent_context.trace_id, "032x")
        agent_span_id = span_id = format(agent_context.span_id, "016x")

        # Latencia dinámica: base_latency_ms ± LATENCY_JITTER
        started = time.perf_counter()
        if not settings.scale_mode():
            latency_ms = profile.base_latency_ms * random.uniform(
                1 - LATENCY_JITTER, 1 + LATENCY_JITTER
            )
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
            logging_strategy=combo.logging.name,
            otel_strategy=otel.name,
        )
        if not structured:
            log_payload = dlp.strip_correlation(log_payload)
            metrics.record_loss(
                team_id=profile.team_id,
                arch_pattern=combo.label,
                reason="unstructured_log",
            )
        telemetry.emit_log(log_payload)

        tools_executed: list[ToolResult] = []
        fault_type = http_request.headers.get("x-lab-fault-type", "NONE")
        for command in plan.commands:
            outbound_headers: dict[str, str] = {}
            if otel.propagate_to_tools:
                inject(outbound_headers)
            if fault_type == "CONTEXT_HEADER_STRIP":
                outbound_headers.pop("traceparent", None)
                outbound_headers.pop("tracestate", None)
            elif (
                otel.propagate_to_agent
                and not otel.propagate_to_tools
                and not tools_executed
            ):
                metrics.record_loss(
                    team_id=profile.team_id,
                    arch_pattern=combo.label,
                    reason="broken_trace_context",
                )
            try:
                if fault_type == "MCP_UPSTREAM_500":
                    raise HTTPException(
                        status_code=500, detail="Injected MCP upstream failure"
                    )
                if fault_type == "MCP_LATENCY_SPIKE":
                    await asyncio.sleep(0.95)
                result, log_payload = await mcp_tools.run_tool(
                    command.tool_name,
                    profile=profile,
                    prompt=request.prompt,
                    headers=outbound_headers,
                    structured_logs=structured,
                    arch_pattern=combo.label,
                    logging_strategy=combo.logging.name,
                    otel_strategy=otel.name,
                )
            except Exception:
                agent_span.set_status(Status(StatusCode.ERROR))
                raise
            if result.get("mcp_fallback"):
                agent_span.set_attribute("mcp.local_fallback", True)
                agent_span.set_status(Status(StatusCode.ERROR))
                metrics.record_loss(
                    team_id=profile.team_id,
                    arch_pattern=combo.label,
                    reason="mcp_access_denied",
                )
            tools_executed.append(ToolResult(**result))
            trace_id = str(result["trace_id"])
            span_id = str(result["span_id"])
        if settings.scale_mode():
            duration_ms = (time.perf_counter() - started) * 1000

    if not settings.scale_mode():
        await combo.logging.dlp_stage(1 + len(plan.commands))

    governance_views.emit_request(
        team_id=profile.team_id,
        agent_id=profile.agent_id,
        otel_strategy=otel.name,
        trace_id=agent_trace_id,
        span_id=agent_span_id,
        correlated=incoming_trace_id is not None
        and incoming_trace_id == agent_trace_id
        and all(
            tool.trace_id == incoming_trace_id and not tool.mcp_fallback
            for tool in tools_executed
        ),
        structured=structured,
        redactions=dlp.count_pii(request.prompt),
        tool_latencies=[(tool.tool, tool.latency_ms) for tool in tools_executed],
        mcp_fallback=any(tool.mcp_fallback for tool in tools_executed),
    )

    return AgentResponse(
        agent_id=profile.agent_id,
        team_id=profile.team_id,
        project_id=profile.project_id,
        test_request_id=request.test_request_id or str(uuid.uuid4()),
        status="success",
        selected_tool=plan.selected_tool,
        simulated_response=f"[{profile.agent_id}] simulated response to: {request.prompt}",
        duration_ms=round(duration_ms, 2),
        tools_executed=tools_executed,
        telemetry_debug=TelemetryDebug(
            trace_id=trace_id,
            span_id=span_id,
            incoming_traceparent=traceparent,
            incoming_trace_id=incoming_trace_id,
            correlated=incoming_trace_id is not None
            and incoming_trace_id == trace_id
            and not any(tool.mcp_fallback for tool in tools_executed),
            structured_log=isinstance(log_payload, dict)
            and dlp.TRACE_FIELD in log_payload
            and dlp.SPAN_FIELD in log_payload,
            log_payload=log_payload,
            agent_trace_id=agent_trace_id,
            agent_span_id=agent_span_id,
            mcp_fallback=any(tool.mcp_fallback for tool in tools_executed),
            mcp_fallback_reason=next(
                (
                    tool.mcp_fallback_reason
                    for tool in tools_executed
                    if tool.mcp_fallback
                ),
                None,
            ),
        ),
    )
