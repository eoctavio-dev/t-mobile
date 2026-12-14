"""Reproducible fault selection for scale experiments."""

import math
import random
from dataclasses import dataclass

from app.traffic_shapes import TrafficState

FAULT_MODES = ("none", "deterministic_cutover", "stochastic_seed", "load_coupled")
FAULT_TYPES = (
    "NONE",
    "ARMOR_FALSE_POSITIVE_403",
    "AGENT_COLD_START_DELAY",
    "CONTEXT_HEADER_STRIP",
    "MCP_UPSTREAM_500",
    "MCP_LATENCY_SPIKE",
    "OTEL_MEMORY_LIMITER_DROP",
)


@dataclass(frozen=True)
class FaultDecision:
    phase: str
    active_fault: str
    effective_fault_prob: float
    http_status: int
    added_latency_ms: float
    strip_mcp_context: bool
    drop_otel_spans: bool
    root_cause_recoverable: bool


class FaultInjectionController:
    def __init__(
        self,
        mode: str = "none",
        fault_rate: float = 0.0,
        fault_types: list[str] | None = None,
        seed: int = 42,
        cutover_start_s: float = 30.0,
        cutover_end_s: float = 60.0,
        recovery_tau_s: float = 10.0,
        burst_sensitivity: float = 0.65,
    ) -> None:
        selected = (
            ["MCP_UPSTREAM_500", "MCP_LATENCY_SPIKE"]
            if fault_types is None
            else fault_types
        )
        if mode not in FAULT_MODES:
            raise ValueError(f"Unknown fault mode: {mode}")
        if not math.isfinite(fault_rate) or not 0 <= fault_rate <= 1:
            raise ValueError("Fault rate must be between 0 and 1")
        if not selected or any(f not in FAULT_TYPES for f in selected):
            raise ValueError("Fault types must contain known fault types")
        if (
            not all(
                math.isfinite(value)
                for value in (
                    cutover_start_s,
                    cutover_end_s,
                    recovery_tau_s,
                    burst_sensitivity,
                )
            )
            or cutover_start_s < 0
            or cutover_end_s <= cutover_start_s
            or recovery_tau_s <= 0
            or burst_sensitivity < 0
        ):
            raise ValueError("Invalid fault window, recovery time or sensitivity")
        self.mode = mode
        self.fault_rate = fault_rate
        self.fault_types = tuple(selected)
        self.seed = seed
        self.start = cutover_start_s
        self.end = cutover_end_s
        self.tau = recovery_tau_s
        self.sensitivity = burst_sensitivity

    def evaluate(
        self,
        elapsed_s: float,
        req_seq: int,
        utilization_rho: float | None = None,
        traffic_state: TrafficState | None = None,
        otel_strategy: str | None = None,
    ) -> FaultDecision:
        if not math.isfinite(elapsed_s) or elapsed_s < 0 or req_seq < 0:
            raise ValueError("Invalid elapsed time or request sequence")
        if utilization_rho is not None and (
            not math.isfinite(utilization_rho) or not 0 <= utilization_rho <= 1
        ):
            raise ValueError("Utilization must be between 0 and 1")
        phase = (
            "1_PRE_FAULT"
            if elapsed_s < self.start
            else "2_FAULT_INJECTION"
            if elapsed_s < self.end
            else "3_RECOVERY"
        )
        probability = self.fault_rate
        if self.mode == "none":
            probability = 0.0
        elif self.mode == "deterministic_cutover":
            if phase == "1_PRE_FAULT":
                probability = 0.0
            elif phase == "3_RECOVERY":
                probability *= math.exp(-(elapsed_s - self.end) / self.tau)
        elif self.mode == "load_coupled":
            if traffic_state is None:
                raise ValueError("load_coupled requires a traffic state")
            probability = min(
                0.95,
                probability
                * (
                    1
                    + self.sensitivity
                    * max(0.0, traffic_state.rps_multiplier - 1) ** 1.5
                ),
            )
        choices = [
            f
            for f in self.fault_types
            if f != "OTEL_MEMORY_LIMITER_DROP"
            or (utilization_rho is not None and utilization_rho > 0.85)
        ]
        if self.mode == "load_coupled" and traffic_state is not None:
            preferred: tuple[str, ...] = ()
            if traffic_state.force_otel_drift:
                preferred = ("CONTEXT_HEADER_STRIP",)
            elif traffic_state.attack_ratio >= 0.30:
                preferred = ("ARMOR_FALSE_POSITIVE_403", "MCP_UPSTREAM_500")
            elif traffic_state.rps_multiplier >= 2.2:
                preferred = (
                    "AGENT_COLD_START_DELAY",
                    "MCP_LATENCY_SPIKE",
                    "OTEL_MEMORY_LIMITER_DROP",
                )
            matching = [fault for fault in choices if fault in preferred]
            choices = matching or choices
            if traffic_state.force_otel_drift and otel_strategy == "w3c_full_otel":
                choices = [
                    fault for fault in choices if fault != "CONTEXT_HEADER_STRIP"
                ]
        rng = random.Random(f"{self.seed}:{req_seq}:fault")
        active = (
            rng.choice(choices) if choices and rng.random() < probability else "NONE"
        )
        return FaultDecision(
            phase=phase,
            active_fault=active,
            effective_fault_prob=probability,
            http_status=403
            if active == "ARMOR_FALSE_POSITIVE_403"
            else 500
            if active == "MCP_UPSTREAM_500"
            else 200,
            added_latency_ms=950.0 if active == "MCP_LATENCY_SPIKE" else 0.0,
            strip_mcp_context=active == "CONTEXT_HEADER_STRIP",
            drop_otel_spans=active == "OTEL_MEMORY_LIMITER_DROP",
            root_cause_recoverable=False,
        )
