"""Deterministic multi-layer stochastic fault injector across Gateway, Agent, MCP, and OTel."""
from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass

FAULT_LAYERS = {
    "gateway_armor": ("ARMOR_FALSE_POSITIVE_403", 403, 15.0),
    "agent_orchestrator": ("AGENT_COLD_START_DELAY", 200, 350.0),
    "mcp_tools": ("MCP_UPSTREAM_500", 500, 120.0),
    "otel_collector": ("OTEL_MEMORY_LIMITER_DROP", 200, 25.0),
}


@dataclass(frozen=True)
class InjectedFault:
    layer: str
    fault_type: str
    status_code: int
    added_latency_ms: float
    dropped_telemetry: bool
    fault_phase: str


def _parse_window(fault_window: str | None) -> tuple[float, float]:
    if not fault_window or ":" not in fault_window:
        return (30.0, 60.0)
    try:
        start_s, end_s = fault_window.split(":", 1)
        return (float(start_s), float(end_s))
    except ValueError:
        return (30.0, 60.0)


def evaluate_layer_fault(
    *,
    seed: int,
    request_index: int,
    fault_mode: str,
    fault_rate: float,
    rps_multiplier: float = 1.0,
    fault_window: str | None = "30:60",
    progress_pct: float = 0.0,
) -> InjectedFault | None:
    if fault_mode == "none" or fault_rate <= 0.0:
        return None

    w_start, w_end = _parse_window(fault_window)
    effective_rate = fault_rate
    phase = "STOCHASTIC"

    if fault_mode == "deterministic_cutover":
        if progress_pct < w_start:
            phase = "1_PRE_FAULT"
            return None
        elif w_start <= progress_pct <= w_end:
            phase = "2_FAULT_INJECTION"
            effective_rate = fault_rate
        else:
            phase = "3_RECOVERY"
            decay = math.exp(-0.18 * (progress_pct - w_end))
            effective_rate = fault_rate * decay
    elif fault_mode == "load_coupled":
        phase = "LOAD_COUPLED"
        effective_rate = min(0.85, fault_rate * max(1.0, rps_multiplier ** 1.35))

    digest = hashlib.sha256(f"{seed}:{request_index}:{fault_mode}".encode()).hexdigest()
    rng = random.Random(int(digest[:16], 16))

    if rng.random() >= effective_rate:
        return None

    layer = rng.choice(list(FAULT_LAYERS.keys()))
    fault_type, status_code, base_penalty_ms = FAULT_LAYERS[layer]
    jittered_ms = round(base_penalty_ms * rng.uniform(0.7, 2.2), 2)

    return InjectedFault(
        layer=layer,
        fault_type=fault_type,
        status_code=status_code,
        added_latency_ms=jittered_ms,
        dropped_telemetry=(layer == "otel_collector"),
        fault_phase=phase,
    )
