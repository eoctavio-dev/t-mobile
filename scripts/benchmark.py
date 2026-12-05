"""Carga concurrente sintética contra las 3 estrategias (en proceso, sin red)."""

import asyncio
import logging
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import telemetry
from app.agents import AGENTS
from app.main import app
from app.synthetic_generator import SyntheticPromptFactory

REQUESTS_PER_PATTERN = 60
CONCURRENCY = 20
PATTERNS = ("centralized", "broken_otel", "hybrid_otel")
COLUMNS = (
    "total_requests",
    "errors",
    "loss_total",
    "p50_ms",
    "p95_ms",
    "p99_ms",
    "inflight",
)


async def run_pattern(client: httpx.AsyncClient, pattern: str) -> None:
    factory = SyntheticPromptFactory(seed=42)
    team_agents = {a.team_id: a.agent_id for a in AGENTS.values()}
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one() -> None:
        sample = factory.create(factory.random.choice(factory.domains))
        async with gate:
            await client.post(
                f"/agentes/{team_agents[f'team-{sample.domain}']}/invoke",
                json={"prompt": sample.prompt},
                headers={"X-Arch-Pattern": pattern},
            )

    await asyncio.gather(*(one() for _ in range(REQUESTS_PER_PATTERN)))


async def main() -> None:
    telemetry.mcp_logger.setLevel(logging.CRITICAL)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://bench") as c:
        for pattern in PATTERNS:
            await run_pattern(c, pattern)
        summary = (await c.get("/metrics/summary")).json()

    print(f"\n{REQUESTS_PER_PATTERN} requests/pattern, concurrency {CONCURRENCY}\n")
    print(f"{'pattern':<14}" + "".join(f"{col:>16}" for col in COLUMNS))
    for pattern in PATTERNS:
        row = summary.get(pattern, {})
        print(f"{pattern:<14}" + "".join(f"{row.get(col, 0):>16}" for col in COLUMNS))
    for pattern in PATTERNS:
        print(f"{pattern} loss: {summary[pattern]['telemetry_loss']}")


if __name__ == "__main__":
    asyncio.run(main())
