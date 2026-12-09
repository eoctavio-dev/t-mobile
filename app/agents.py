import re

from app import settings
from app.model import AgentProfile

AGENTS: dict[str, AgentProfile] = {
    profile.agent_id: profile
    for profile in (
        AgentProfile(
            agent_id="agent-network-0001",
            team_id="team-network",
            project_id="project-network-ops",
            model_provider="simulated-provider-a",
            base_latency_ms=120,
            allowed_tools=["network_diagnostics"],
        ),
        AgentProfile(
            agent_id="agent-network-0002",
            team_id="team-network",
            project_id="project-network-ops",
            model_provider="simulated-provider-b",
            base_latency_ms=200,
            allowed_tools=["network_diagnostics", "capacity_report"],
        ),
        AgentProfile(
            agent_id="agent-cyber-0001",
            team_id="team-cyber",
            project_id="project-threat-response",
            model_provider="simulated-provider-a",
            base_latency_ms=300,
            allowed_tools=["threat_intel", "log_query"],
        ),
        AgentProfile(
            agent_id="agent-payments-0001",
            team_id="team-payments",
            project_id="project-billing",
            model_provider="simulated-provider-c",
            base_latency_ms=150,
            allowed_tools=["billing_lookup", "fraud_score"],
        ),
        AgentProfile(
            agent_id="agent-support-0001",
            team_id="team-support",
            project_id="project-customer-care",
            model_provider="simulated-provider-b",
            base_latency_ms=80,
            allowed_tools=["ticket_search", "knowledge_base_search"],
        ),
    )
}

SCALE_TEAMS = ("payments", "network", "cyber", "support")


def resolve_agent(agent_id: str) -> AgentProfile | None:
    profile = AGENTS.get(agent_id)
    if profile is not None:
        return profile
    if settings.scale_mode() and re.fullmatch(r"agent-[0-9]{5}", agent_id):
        number = int(agent_id[6:])
        if 1 <= number <= 50000:
            team = SCALE_TEAMS[(number - 1) % len(SCALE_TEAMS)]
            template = AGENTS[f"agent-{team}-0001"]
            return template.model_copy(update={"agent_id": agent_id})
    return None


def register_virtual(count: int) -> list[str]:
    """Registra agentes virtuales (clones de los perfiles base) hasta tener `count`."""
    base = [a for a in AGENTS.values() if not a.agent_id.startswith("virtual-")]
    for index in range(max(0, count - len(base))):
        template = base[index % len(base)]
        virtual_id = f"virtual-{template.team_id}-{index:05d}"
        AGENTS[virtual_id] = template.model_copy(update={"agent_id": virtual_id})
    return [a.agent_id for a in AGENTS.values()]


def unregister_virtual() -> None:
    for agent_id in [i for i in AGENTS if i.startswith("virtual-")]:
        del AGENTS[agent_id]
