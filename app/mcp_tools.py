import asyncio
import random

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


async def run_tool(tool_name: str) -> dict[str, object]:
    if tool_name not in TOOL_CATALOG:
        raise KeyError(f"Unknown MCP tool '{tool_name}'")

    latency_ms = random.uniform(*TOOL_LATENCY_RANGE_MS)
    await asyncio.sleep(latency_ms / 1000)
    return {
        "tool": tool_name,
        "status": "success",
        "latency_ms": round(latency_ms, 2),
        "result": TOOL_CATALOG[tool_name],
    }
