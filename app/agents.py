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
            allowed_tools=["topology_lookup", "ping_check"],
        ),
        AgentProfile(
            agent_id="agent-network-0002",
            team_id="team-network",
            project_id="project-network-ops",
            model_provider="simulated-provider-b",
            base_latency_ms=200,
            allowed_tools=["topology_lookup", "capacity_report"],
        ),
        AgentProfile(
            agent_id="agent-cyber-0001",
            team_id="team-cyber",
            project_id="project-threat-response",
            model_provider="simulated-provider-a",
            base_latency_ms=300,
            allowed_tools=["threat_intel_search", "log_query"],
        ),
        AgentProfile(
            agent_id="agent-payments-0001",
            team_id="team-payments",
            project_id="project-billing",
            model_provider="simulated-provider-c",
            base_latency_ms=150,
            allowed_tools=["transaction_lookup", "fraud_score"],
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
