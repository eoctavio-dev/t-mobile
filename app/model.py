from pydantic import BaseModel, Field


class AgentProfile(BaseModel):
    agent_id: str
    team_id: str
    project_id: str
    model_provider: str
    base_latency_ms: int = Field(gt=0)
    allowed_tools: list[str]


class AgentRequest(BaseModel):
    prompt: str
    test_request_id: str | None = None


class GatewayRequest(AgentRequest):
    agent_id: str


class ToolResult(BaseModel):
    tool: str
    status: str
    latency_ms: float
    had_spike: bool = False
    result: dict[str, object]
    trace_id: str
    span_id: str
    mcp_trace_id: str | None = None
    mcp_span_id: str | None = None
    mcp_fallback: bool = False
    mcp_fallback_reason: str | None = None


class TelemetryDebug(BaseModel):
    trace_id: str
    span_id: str
    incoming_traceparent: str | None
    incoming_trace_id: str | None
    correlated: bool
    structured_log: bool
    log_payload: dict[str, object]
    agent_trace_id: str | None = None
    agent_span_id: str | None = None
    mcp_fallback: bool = False
    mcp_fallback_reason: str | None = None


class AgentResponse(BaseModel):
    agent_id: str
    team_id: str
    project_id: str
    test_request_id: str
    status: str
    simulated_response: str
    selected_tool: str | None = None
    duration_ms: float
    tools_executed: list[ToolResult] = Field(default_factory=list)
    telemetry_debug: TelemetryDebug | None = None
