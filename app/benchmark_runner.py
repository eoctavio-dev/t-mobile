"""Corre la matriz Logging x OTel con tráfico sintético y construye el dataset."""

import asyncio
import logging
import os
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import FastAPI
from opentelemetry.context import Context
from opentelemetry.propagate import inject
from pydantic import BaseModel, Field

from app import agents as agent_registry
from app import auth_context, strategies, telemetry
from app.agents import AGENTS
from app.dataset_exporter import SCALING_COLUMNS, export_datasets, write_scaling
from app.synthetic_generator import SyntheticPrompt, SyntheticPromptFactory


class MatrixConfig(BaseModel):
    runs: int = Field(3, ge=1, le=10)
    requests_per_run: int = Field(20, ge=1, le=200)
    concurrency: int = Field(20, ge=1, le=100)
    seed: int | None = None


class QuotaConfig(BaseModel):
    dlp_slots: int = Field(8, ge=1, le=1000)
    dlp_queue_limit: int = Field(400, ge=0, le=10000)
    dlp_service_ms: float = Field(20.0, ge=0, le=1000)
    sink_active_limit: int = Field(100000, ge=1)
    sink_agent_quota: int | None = Field(100, ge=1)


class ScalingConfig(BaseModel):
    agent_counts: list[Annotated[int, Field(ge=1, le=2000)]] = Field(
        default_factory=lambda: [5, 100, 500], max_length=6
    )
    concurrencies: list[Annotated[int, Field(ge=1, le=500)]] = Field(
        default_factory=lambda: [20, 200], max_length=6
    )
    seed: int | None = None
    quotas: QuotaConfig = Field(default_factory=QuotaConfig)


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
    forwarded_token: str | None = None,
) -> dict[str, object]:
    logging_name, otel_name = combo_id.split("+")
    headers = {
        "X-Logging-Strategy": logging_name,
        "X-Otel-Strategy": otel_name,
    }
    token = forwarded_token or auth_context.get_forwarded_auth_token()
    if token:
        headers["X-MCP-Auth-Token"] = token
    async with gate:
        with telemetry.tracer.start_as_current_span(
            "benchmark.request", context=Context()
        ) as span:
            incoming = format(span.get_span_context().trace_id, "032x")
            inject(headers)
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
    remote = os.getenv("MCP_MODE", "local").strip().lower() == "remote"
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
        and debug.get("incoming_trace_id") == incoming
        and debug.get("agent_trace_id") == incoming
        and all(
            t["trace_id"] == incoming
            and not t["mcp_fallback"]
            and (not remote or t["mcp_trace_id"] == incoming)
            for t in tools
        ),
        "structured_log_intact": bool(debug.get("structured_log")),
        "pii_leaked": False,  # se audita contra los logs capturados
    }


def _team_pools() -> dict[str, list[str]]:
    pools: dict[str, list[str]] = {}
    for profile in AGENTS.values():
        pools.setdefault(profile.team_id, []).append(profile.agent_id)
    return pools


def _make_traffic(
    factory: SyntheticPromptFactory, count: int
) -> tuple[list[SyntheticPrompt], list[str]]:
    samples = [
        factory.create(factory.random.choice(factory.domains)) for _ in range(count)
    ]
    pools = _team_pools()
    agents = [factory.random.choice(pools[f"team-{s.domain}"]) for s in samples]
    return samples, agents


async def _run_combo(
    client: httpx.AsyncClient,
    capture: _Capture,
    combo_id: str,
    samples: list[SyntheticPrompt],
    agents: list[str],
    run_id: int,
    concurrency: int,
    forwarded_token: str | None = None,
) -> list[dict[str, object]]:
    strategies.LOGGING_STRATEGIES[combo_id.split("+")[0]].reset()
    capture.lines.clear()
    gate = asyncio.Semaphore(concurrency)
    rows = await asyncio.gather(
        *(
            _send(client, gate, s, a, run_id, combo_id, forwarded_token)
            for s, a in zip(samples, agents, strict=True)
        )
    )
    emitted = "\n".join(capture.lines)
    for row, sample in zip(rows, samples, strict=True):
        row["pii_leaked"] = any(v in emitted for v in sample.expected_pii.values())
    return list(rows)


class _QuietLogs:
    """Captura los logs del laboratorio sin imprimirlos en stderr."""

    def __enter__(self) -> _Capture:
        self.capture = _Capture()
        self.saved = telemetry.mcp_logger.handlers[:]
        telemetry.mcp_logger.handlers = [self.capture]
        return self.capture

    def __exit__(self, *exc: object) -> None:
        telemetry.mcp_logger.handlers = self.saved


async def run_matrix(
    app: FastAPI,
    config: MatrixConfig,
    output_dir: Path | None = None,
    *,
    forwarded_token: str | None = None,
) -> dict[str, object]:
    request_rows: list[dict[str, object]] = []
    summary_rows: list[dict[str, object]] = []
    transport = httpx.ASGITransport(app=app)
    with _QuietLogs() as capture:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://matrix"
        ) as client:
            for run_id in range(1, config.runs + 1):
                seed = None if config.seed is None else config.seed + run_id
                samples, agents = _make_traffic(
                    SyntheticPromptFactory(seed=seed), config.requests_per_run
                )
                for combo_id in strategies.all_combination_ids():
                    rows = await _run_combo(
                        client,
                        capture,
                        combo_id,
                        samples,
                        agents,
                        run_id,
                        config.concurrency,
                        forwarded_token,
                    )
                    request_rows.extend(rows)
                    logging_name, otel_name = combo_id.split("+")
                    summary_rows.append(
                        {
                            "run_id": run_id,
                            "combination_id": combo_id,
                            "logging_strategy": logging_name,
                            "otel_strategy": otel_name,
                            **summarize(rows),
                        }
                    )

    files = export_datasets(request_rows, summary_rows, output_dir)
    ranking = rank(request_rows)
    return {
        "config": config.model_dump(),
        "total_requests": len(request_rows),
        "files": files,
        "request_rows": request_rows,
        "summary_rows": summary_rows,
        "ranking": ranking,
        "recommended_combination": ranking[0]["combination_id"],
    }


async def run_scaling(
    app: FastAPI,
    config: ScalingConfig,
    output_dir: Path | None = None,
    *,
    forwarded_token: str | None = None,
) -> dict[str, object]:
    """Barrido agentes x concurrencia por combinación, con cuotas simuladas."""
    rows_out: list[dict[str, object]] = []
    request_rows: list[dict[str, object]] = []
    strategies.apply_quotas(strategies.Quotas(**config.quotas.model_dump()))
    transport = httpx.ASGITransport(app=app)
    try:
        with _QuietLogs() as capture:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://scaling"
            ) as client:
                for agent_count in config.agent_counts:
                    agent_registry.unregister_virtual()
                    agent_registry.register_virtual(agent_count)
                    for concurrency in config.concurrencies:
                        seed = (
                            None if config.seed is None else config.seed + concurrency
                        )
                        samples, agents = _make_traffic(
                            SyntheticPromptFactory(seed=seed), max(2 * concurrency, 40)
                        )
                        for combo_id in strategies.all_combination_ids():
                            rows = await _run_combo(
                                client,
                                capture,
                                combo_id,
                                samples,
                                agents,
                                1,
                                concurrency,
                                forwarded_token,
                            )
                            request_rows.extend(
                                {
                                    **row,
                                    "agents": len(AGENTS),
                                    "concurrency": concurrency,
                                }
                                for row in rows
                            )
                            logging_name, otel_name = combo_id.split("+")
                            rows_out.append(
                                {
                                    "agents": len(AGENTS),
                                    "concurrency": concurrency,
                                    "combination_id": combo_id,
                                    "logging_strategy": logging_name,
                                    "otel_strategy": otel_name,
                                    **summarize(rows),
                                }
                            )
    finally:
        agent_registry.unregister_virtual()
        strategies.reset_quotas()

    path = write_scaling(rows_out, output_dir)
    return {
        "config": config.model_dump(),
        "scaling_csv": path,
        "rows": rows_out,
        "request_rows": request_rows,
        "summary_rows": rows_out,
        "columns": SCALING_COLUMNS,
    }
