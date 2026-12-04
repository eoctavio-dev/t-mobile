import asyncio
import random
import time
import uuid

from fastapi import FastAPI, HTTPException

from app.agents import AGENTS
from app.model import AgentProfile, AgentRequest, AgentResponse

LATENCY_JITTER = 0.5

app = FastAPI()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy", "service": "agen-simulator"}


@app.get("/agentes")
def list_agents() -> list[AgentProfile]:
    return list(AGENTS.values())


@app.post("/agentes/{agent_id}/invoke")
async def invoke_agent(agent_id: str, request: AgentRequest) -> AgentResponse:
    profile = AGENTS.get(agent_id)
    if profile is None:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' not found")

    # Latencia dinámica: base_latency_ms ± LATENCY_JITTER
    latency_ms = profile.base_latency_ms * random.uniform(
        1 - LATENCY_JITTER, 1 + LATENCY_JITTER
    )
    started = time.perf_counter()
    await asyncio.sleep(latency_ms / 1000)
    duration_ms = (time.perf_counter() - started) * 1000

    return AgentResponse(
        agent_id=profile.agent_id,
        team_id=profile.team_id,
        project_id=profile.project_id,
        test_request_id=request.test_request_id or str(uuid.uuid4()),
        status="success",
        simulated_response=f"[{profile.agent_id}] simulated response to: {request.prompt}",
        duration_ms=round(duration_ms, 2),
    )
