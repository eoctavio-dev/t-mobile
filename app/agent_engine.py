"""Adapter/Command: modelo determinístico que decide qué herramienta MCP usar."""

from dataclasses import dataclass

from app.mcp_tools import TOOL_CATALOG
from app.model import AgentProfile

# Reglas de dominio en orden de prioridad: (palabras clave, herramienta).
TOOL_RULES: list[tuple[tuple[str, ...], str]] = [
    (("fraud", "chargeback"), "fraud_score"),
    (("invoice", "charge", "refund", "billing", "card"), "billing_lookup"),
    (("sim swap", "threat", "leaked", "exposed", "incident"), "threat_intel"),
    (("anomal", "audit"), "log_query"),
    (("capacity", "utilization"), "capacity_report"),
    (("packet", "tower", "latency", "signal"), "network_diagnostics"),
    (("ticket", "activate", "device"), "ticket_search"),
    (("plan", "how to", "faq"), "knowledge_base_search"),
]


class UnauthorizedToolError(Exception):
    pass


@dataclass(frozen=True)
class ToolCommand:
    tool_name: str
    primary: bool


@dataclass(frozen=True)
class AgentPlan:
    selected_tool: str
    commands: list[ToolCommand]


class DeterministicModelAdapter:
    """Sustituye al LLM: misma entrada, misma decisión."""

    def select_tool(self, profile: AgentProfile, prompt: str) -> str:
        if not profile.allowed_tools:
            raise UnauthorizedToolError(f"{profile.agent_id} has no allowed tools")
        text = prompt.lower()
        for keywords, tool in TOOL_RULES:
            if tool in profile.allowed_tools and any(k in text for k in keywords):
                return tool
        return profile.allowed_tools[0]

    def plan(self, profile: AgentProfile, prompt: str) -> AgentPlan:
        """Plan de ejecución; la herramienta elegida se valida contra la lista permitida."""
        selected = self.select_tool(profile, prompt)
        if selected not in profile.allowed_tools or selected not in TOOL_CATALOG:
            raise UnauthorizedToolError(
                f"{selected} not allowed for {profile.agent_id}"
            )
        # Se ejecutan todas las herramientas permitidas (retrocompatibilidad).
        commands = [
            ToolCommand(t, primary=t == selected) for t in profile.allowed_tools
        ]
        return AgentPlan(selected_tool=selected, commands=commands)
