"""Corre la matriz Logging x OTel con tráfico sintético y construye el dataset."""

import asyncio
import logging
import secrets
from pathlib import Path

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, Field

from app import strategies, telemetry
from app.agents import AGENTS
from app.dataset_exporter import export_datasets
from app.synthetic_generator import SyntheticPrompt, SyntheticPromptFactory

DATASET_DIR = Path("datasets")


class MatrixConfig(BaseModel):
    runs: int = Field(3, ge=1, le=10)
    requests_per_run: int = Field(20, ge=1, le=200)
    concurrency: int = Field(20, ge=1, le=100)
    seed: int | None = None


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


def percentile(values: list[float], q: float) -> float:
    """Percentil con interpolación lineal sobre valores exactos."""
    if not values:
        return 0.0
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def pct(part: int, total: int) -> float:
    return round(100 * part / total, 2) if total else 0.0


def summarize(rows: list[dict[str, object]]) -> dict[str, object]:
    total = len(rows)
    ok = [r for r in rows if r["http_status"] == 200]
    latencies = [float(r["latency_ms"]) for r in ok]
    return {
        "requests": total,
        "success_rate_pct": pct(len(ok), total),
        "error_429_pct": pct(sum(r["http_status"] == 429 for r in rows), total),
        "error_507_pct": pct(sum(r["http_status"] == 507 for r in rows), total),
        "e2e_correlation_pct": pct(
            sum(
                bool(r["trace_propagated"] and r["structured_log_intact"]) for r in rows
            ),
            total,
        ),
        "pii_leak_pct": pct(sum(bool(r["pii_leaked"]) for r in rows), total),
        "p50_ms": round(percentile(latencies, 0.50), 2),
        "p95_ms": round(percentile(latencies, 0.95), 2),
        "p99_ms": round(percentile(latencies, 0.99), 2),
    }


def rank(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Ordena por fuga de PII, confiabilidad, correlación y latencia P95/P99."""
    ranking = []
    for combination_id in strategies.all_combination_ids():
        subset = [r for r in rows if r["combination_id"] == combination_id]
        ranking.append({"combination_id": combination_id, **summarize(subset)})
    ranking.sort(
        key=lambda s: (
            s["pii_leak_pct"],
            -s["success_rate_pct"],
            -s["e2e_correlation_pct"],
            s["p95_ms"],
            s["p99_ms"],
        )
    )
    for position, entry in enumerate(ranking, start=1):
        entry["rank"] = position
    return ranking


async def _send(
    client: httpx.AsyncClient,
    gate: asyncio.Semaphore,
    sample: SyntheticPrompt,
    agent_id: str,
    run_id: int,
    combo_id: str,
) -> dict[str, object]:
    logging_name, otel_name = combo_id.split("+")
    incoming = secrets.token_hex(16)
    headers = {
        "X-Logging-Strategy": logging_name,
        "X-Otel-Strategy": otel_name,
        "traceparent": f"00-{incoming}-{secrets.token_hex(8)}-01",
    }
    async with gate:
        loop = asyncio.get_running_loop()
        started = loop.time()
        response = await client.post(
            f"/agentes/{agent_id}/invoke",
            json={"prompt": sample.prompt},
            headers=headers,
        )
        latency_ms = (loop.time() - started) * 1000

    body = response.json() if response.status_code == 200 else {}
    tools = body.get("tools_executed", [])
    debug = body.get("telemetry_debug") or {}
    return {
        "run_id": run_id,
        "combination_id": combo_id,
        "logging_strategy": logging_name,
        "otel_strategy": otel_name,
        "agent_id": agent_id,
        "team_id": AGENTS[agent_id].team_id,
        "selected_tool": body.get("selected_tool"),
        "http_status": response.status_code,
        "latency_ms": round(latency_ms, 2),
        "mcp_had_spike": any(t["had_spike"] for t in tools),
        "trace_propagated": bool(tools)
        and all(t["trace_id"] == incoming for t in tools),
        "structured_log_intact": bool(debug.get("structured_log")),
        "pii_leaked": False,  # se audita contra los logs capturados
    }


async def run_matrix(
    app: FastAPI, config: MatrixConfig, output_dir: Path | None = None
) -> dict[str, object]:
    request_rows: list[dict[str, object]] = []
    summary_rows: list[dict[str, object]] = []
    capture = _Capture()
    saved_handlers = telemetry.mcp_logger.handlers[:]
    telemetry.mcp_logger.handlers = [capture]  # sin ruido en stderr
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://matrix"
        ) as client:
            for run_id in range(1, config.runs + 1):
                seed = None if config.seed is None else config.seed + run_id
                factory = SyntheticPromptFactory(seed=seed)
                samples = [
                    factory.create(factory.random.choice(factory.domains))
                    for _ in range(config.requests_per_run)
                ]
                agents = [
                    factory.random.choice(
                        [
                            a.agent_id
                            for a in AGENTS.values()
                            if a.team_id == f"team-{s.domain}"
                        ]
                    )
                    for s in samples
                ]
                for combo_id in strategies.all_combination_ids():
                    capture.lines.clear()
                    gate = asyncio.Semaphore(config.concurrency)
                    rows = await asyncio.gather(
                        *(
                            _send(client, gate, s, a, run_id, combo_id)
                            for s, a in zip(samples, agents, strict=True)
                        )
                    )
                    emitted = "\n".join(capture.lines)
                    for row, sample in zip(rows, samples, strict=True):
                        row["pii_leaked"] = any(
                            value in emitted for value in sample.expected_pii.values()
                        )
                    request_rows.extend(rows)
                    summary_rows.append(
                        {
                            "run_id": run_id,
                            "combination_id": combo_id,
                            "logging_strategy": combo_id.split("+")[0],
                            "otel_strategy": combo_id.split("+")[1],
                            **summarize(rows),
                        }
                    )
    finally:
        telemetry.mcp_logger.handlers = saved_handlers

    files = export_datasets(request_rows, summary_rows, output_dir or DATASET_DIR)
    ranking = rank(request_rows)
    return {
        "config": config.model_dump(),
        "total_requests": len(request_rows),
        "files": files,
        "ranking": ranking,
        "recommended_combination": ranking[0]["combination_id"],
    }
