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


class AgentResponse(BaseModel):
    agent_id: str
    team_id: str
    project_id: str
    test_request_id: str
    status: str
    simulated_response: str
    duration_ms: float
