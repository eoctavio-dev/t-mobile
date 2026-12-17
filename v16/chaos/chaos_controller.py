#!/usr/bin/env python3
import json
import random
import subprocess
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List

from v16.chaos.resilience_metrics import compare_architectures_monte_carlo, compute_run_resilience_metrics
from v16.chaos.stochastic_engine import ChaosStochasticEngine, FaultEvent, export_scenario_manifest

DEFAULT_GEAP_GRAPH: Dict[str, List[Dict[str, Any]]] = {
    "mcp_server": [
        {"target": "agent_worker", "coupling_weight": 0.82, "delay_s": 1.1, "induced_fault": "cpu_saturation", "amplification": 0.92},
        {"target": "otel_collector", "coupling_weight": 0.55, "delay_s": 1.5, "induced_fault": "event_duplication", "amplification": 0.85},
    ],
    "agent_worker": [
        {"target": "otel_collector", "coupling_weight": 0.76, "delay_s": 0.9, "induced_fault": "traffic_spike", "amplification": 0.95},
        {"target": "storage_sink", "coupling_weight": 0.60, "delay_s": 2.0, "induced_fault": "network_latency", "amplification": 0.80},
    ],
    "otel_collector": [
        {"target": "storage_sink", "coupling_weight": 0.70, "delay_s": 1.4, "induced_fault": "packet_loss", "amplification": 0.88},
    ],
}

ARCHITECTURE_PROFILES: Dict[str, Dict[str, float]] = {
    # --- Eje 1: centralized_sinks (DLP central + copia física Log Sinks, cuello de botella y cuotas 429/507) ---
    "centralized_sinks__broken_otel__bq_direct": {
        "base_p95_ms": 92.0,
        "drain_capacity_rps": 980.0,
        "buffer_limit_events": 10000.0,
        "retry_dampening": 0.52,
        "otel_persistence_factor": 0.720,  # textPayload aplastado + 0% correlación E2E + cuotas BQ/Sinks
        "io_sensitivity": 0.80,
        "cost_usd_per_hour": 2.45,
    },
    "centralized_sinks__broken_otel__bq_pubsub": {
        "base_p95_ms": 78.0,
        "drain_capacity_rps": 1120.0,
        "buffer_limit_events": 24000.0,
        "retry_dampening": 0.62,
        "otel_persistence_factor": 0.760,
        "io_sensitivity": 0.72,
        "cost_usd_per_hour": 2.30,
    },
    "centralized_sinks__partial_otel__bq_pubsub": {
        "base_p95_ms": 74.0,
        "drain_capacity_rps": 1160.0,
        "buffer_limit_events": 26000.0,
        "retry_dampening": 0.66,
        "otel_persistence_factor": 0.885,  # pierde contexto en saltos MCP asíncronos
        "io_sensitivity": 0.70,
        "cost_usd_per_hour": 2.35,
    },
    "centralized_sinks__w3c_full_otel__bq_pubsub": {
        "base_p95_ms": 71.0,
        "drain_capacity_rps": 1190.0,
        "buffer_limit_events": 28000.0,
        "retry_dampening": 0.70,
        "otel_persistence_factor": 0.965,  # W3C intacto, pero limitado por DLP central y Log Sinks
        "io_sensitivity": 0.68,
        "cost_usd_per_hour": 2.40,
    },
    # --- Eje 2: decentralized_sinks (DLP local pre-logger, pero mantiene copia física por Log Sinks) ---
    "decentralized_sinks__broken_otel__bq_pubsub": {
        "base_p95_ms": 56.0,
        "drain_capacity_rps": 1360.0,
        "buffer_limit_events": 34000.0,
        "retry_dampening": 0.72,
        "otel_persistence_factor": 0.780,
        "io_sensitivity": 0.58,
        "cost_usd_per_hour": 1.85,
    },
    "decentralized_sinks__partial_otel__bq_pubsub": {
        "base_p95_ms": 53.0,
        "drain_capacity_rps": 1410.0,
        "buffer_limit_events": 36000.0,
        "retry_dampening": 0.76,
        "otel_persistence_factor": 0.905,
        "io_sensitivity": 0.55,
        "cost_usd_per_hour": 1.90,
    },
    "decentralized_sinks__w3c_full_otel__bq_direct": {
        "base_p95_ms": 64.0,
        "drain_capacity_rps": 1280.0,
        "buffer_limit_events": 18000.0,
        "retry_dampening": 0.71,
        "otel_persistence_factor": 0.955,  # Diagnóstico v0.11: Sinks + BQ directo saturan bajo ráfagas
        "io_sensitivity": 0.62,
        "cost_usd_per_hour": 1.98,
    },
    "decentralized_sinks__w3c_full_otel__bq_pubsub": {
        "base_p95_ms": 49.0,
        "drain_capacity_rps": 1480.0,
        "buffer_limit_events": 42000.0,
        "retry_dampening": 0.80,
        "otel_persistence_factor": 0.978,  # Aísla límite de Log Sinks sin duplicación BQ
        "io_sensitivity": 0.52,
        "cost_usd_per_hour": 1.92,
    },
    # --- Eje 3: hybrid_log_views (DLP local pre-logger + Log Buckets/Views IAM sin duplicar datos) ---
    "hybrid_log_views__broken_otel__bq_pubsub": {
        "base_p95_ms": 41.0,
        "drain_capacity_rps": 1720.0,
        "buffer_limit_events": 65000.0,
        "retry_dampening": 0.82,
        "otel_persistence_factor": 0.800,  # Escala Log Views, pero falla correlación E2E por broken_otel
        "io_sensitivity": 0.35,
        "cost_usd_per_hour": 1.25,
    },
    "hybrid_log_views__partial_otel__bq_pubsub": {
        "base_p95_ms": 38.0,
        "drain_capacity_rps": 1790.0,
        "buffer_limit_events": 75000.0,
        "retry_dampening": 0.86,
        "otel_persistence_factor": 0.925,  # Pierde trazas solo en invocaciones MCP asíncronas
        "io_sensitivity": 0.32,
        "cost_usd_per_hour": 1.30,
    },
    "hybrid_log_views__w3c_full_otel__bq_direct": {
        "base_p95_ms": 47.0,
        "drain_capacity_rps": 1540.0,
        "buffer_limit_events": 28000.0,
        "retry_dampening": 0.78,
        "otel_persistence_factor": 0.975,  # Aísla penalización de escritura síncrona bq_direct
        "io_sensitivity": 0.42,
        "cost_usd_per_hour": 1.42,
    },
    "hybrid_log_views__w3c_full_otel__bq_pubsub": {
        "base_p95_ms": 32.0,
        "drain_capacity_rps": 1950.0,
        "buffer_limit_events": 110000.0,
        "retry_dampening": 0.93,
        "otel_persistence_factor": 0.999,  # Arquitectura Ganadora: DLP local + W3C full + Log Views + Pub/Sub->BQ
        "io_sensitivity": 0.24,
        "cost_usd_per_hour": 1.34,
    },
}

CHAOS_SCENARIO_CATALOG: List[str] = [
    "01_ablation_cpu_saturation",
    "02_ablation_ram_saturation",
    "03_ablation_network_latency",
    "04_ablation_packet_loss",
    "05_ablation_otel_drop",
    "06_ablation_mcp_interruption",
    "07_ablation_instance_crash",
    "08_ablation_event_duplication",
    "09_ablation_traffic_spike",
    "10_compound_correlated_cascade",
    "11_extreme_catastrophic_cascade",
    "12_ablation_disk_io_throttle",
    "13_ablation_rate_limit_429_storm",
    "14_gray_failure_slow_drain",
    "15_recovery_thundering_herd",
    "16_split_brain_trace_orphan",
    "17_memory_leak_gradual_fatigue",
    "18_multi_wave_diurnal_chaos",
]


def build_scenario_events(scenario_id: str, seed: int, horizon_s: float = 120.0) -> List[FaultEvent]:
    engine = ChaosStochasticEngine(master_seed=seed, horizon_s=horizon_s)

    if scenario_id == "01_ablation_cpu_saturation":
        return engine.generate_reliability_process("cpu_saturation", "agent_worker", weibull_shape_k=1.35, weibull_scale_lambda=26.0)
    if scenario_id == "02_ablation_ram_saturation":
        return engine.generate_reliability_process("ram_saturation", "agent_worker", weibull_shape_k=1.60, weibull_scale_lambda=30.0)
    if scenario_id == "03_ablation_network_latency":
        return engine.generate_reliability_process("network_latency", "storage_sink", weibull_shape_k=1.20, weibull_scale_lambda=24.0)
    if scenario_id == "04_ablation_packet_loss":
        return engine.generate_reliability_process("packet_loss", "storage_sink", weibull_shape_k=1.25, weibull_scale_lambda=25.0)
    if scenario_id == "05_ablation_otel_drop":
        return engine.generate_ctmc_intermittent("otel_collector_drop", "otel_collector", rate_healthy_to_degraded=0.07, rate_degraded_to_down=0.25)
    if scenario_id == "06_ablation_mcp_interruption":
        return engine.generate_ctmc_intermittent("mcp_interruption", "mcp_server", rate_healthy_to_degraded=0.08, rate_degraded_to_down=0.18)
    if scenario_id == "07_ablation_instance_crash":
        return engine.generate_reliability_process("instance_crash", "agent_worker", weibull_shape_k=1.10, weibull_scale_lambda=42.0, repair_lognorm_mu=2.0, repair_lognorm_sigma=0.35, intensity_range=(0.85, 1.0))
    if scenario_id == "08_ablation_event_duplication":
        return engine.generate_hawkes_bursts("event_duplication", "otel_collector", baseline_mu=0.03, excitation_alpha=0.42, decay_beta=0.75)
    if scenario_id == "09_ablation_traffic_spike":
        return engine.generate_hawkes_bursts("traffic_spike", "mcp_server", baseline_mu=0.03, excitation_alpha=0.48, decay_beta=0.70)
    if scenario_id == "10_compound_correlated_cascade":
        rel = engine.generate_reliability_process("cpu_saturation", "agent_worker", weibull_shape_k=1.35, weibull_scale_lambda=30.0)
        hwk = engine.generate_hawkes_bursts("traffic_spike", "mcp_server", baseline_mu=0.028, excitation_alpha=0.45, decay_beta=0.72)
        ctmc = engine.generate_ctmc_intermittent("mcp_interruption", "mcp_server", rate_healthy_to_degraded=0.06)
        corr = engine.generate_correlated_simultaneous(
            [("otel_collector_drop", "otel_collector"), ("network_latency", "storage_sink"), ("ram_saturation", "agent_worker")],
            correlation_rho=0.88,
            start_offset_s=45.0,
            base_duration_s=15.0,
        )
        return engine.propagate_cascade_on_graph(rel + hwk + ctmc + corr, DEFAULT_GEAP_GRAPH, percolation_threshold=0.42)
    if scenario_id == "11_extreme_catastrophic_cascade":
        rel = engine.generate_reliability_process("cpu_saturation", "agent_worker", weibull_shape_k=1.40, weibull_scale_lambda=25.0)
        crash = engine.generate_reliability_process("instance_crash", "agent_worker", weibull_shape_k=1.15, weibull_scale_lambda=48.0, repair_lognorm_mu=1.9, repair_lognorm_sigma=0.30, intensity_range=(0.90, 1.0))
        hwk = engine.generate_hawkes_bursts("traffic_spike", "mcp_server", baseline_mu=0.032, excitation_alpha=0.50, decay_beta=0.68)
        ctmc = engine.generate_ctmc_intermittent("mcp_interruption", "mcp_server", rate_healthy_to_degraded=0.07)
        corr = engine.generate_correlated_simultaneous(
            [("otel_collector_drop", "otel_collector"), ("network_latency", "storage_sink"), ("packet_loss", "storage_sink"), ("ram_saturation", "agent_worker"), ("event_duplication", "otel_collector")],
            correlation_rho=0.92,
            start_offset_s=40.0,
            base_duration_s=18.0,
        )
        return engine.propagate_cascade_on_graph(rel + crash + hwk + ctmc + corr, DEFAULT_GEAP_GRAPH, percolation_threshold=0.35)
    if scenario_id == "12_ablation_disk_io_throttle":
        return engine.generate_reliability_process("disk_io_throttle", "otel_collector", weibull_shape_k=1.80, weibull_scale_lambda=28.0, intensity_range=(0.60, 0.98))
    if scenario_id == "13_ablation_rate_limit_429_storm":
        return engine.generate_hawkes_bursts("rate_limit_429", "mcp_server", baseline_mu=0.035, excitation_alpha=0.52, decay_beta=0.65, mean_duration_s=5.5)
    if scenario_id == "14_gray_failure_slow_drain":
        return engine.generate_ctmc_intermittent("gray_failure_brownout", "agent_worker", rate_healthy_to_degraded=0.09, rate_degraded_to_down=0.04, rate_degraded_to_healthy=0.08, rate_down_to_healthy=0.15)
    if scenario_id == "15_recovery_thundering_herd":
        outage = engine.generate_deterministic([
            {"fault_type": "mcp_interruption", "target_component": "mcp_server", "start_offset_s": 30.0, "duration_s": 14.0, "intensity": 0.95},
            {"fault_type": "traffic_spike", "target_component": "mcp_server", "start_offset_s": 44.2, "duration_s": 16.0, "intensity": 0.98},
            {"fault_type": "event_duplication", "target_component": "otel_collector", "start_offset_s": 44.5, "duration_s": 12.0, "intensity": 0.85},
        ])
        return engine.propagate_cascade_on_graph(outage, DEFAULT_GEAP_GRAPH, percolation_threshold=0.40)
    if scenario_id == "16_split_brain_trace_orphan":
        return engine.generate_correlated_simultaneous(
            [("otel_collector_drop", "otel_collector"), ("packet_loss", "otel_collector"), ("network_latency", "otel_collector")],
            correlation_rho=0.90,
            start_offset_s=28.0,
            base_duration_s=28.0,
        )
    if scenario_id == "17_memory_leak_gradual_fatigue":
        fatigue_steps = [
            {"fault_type": "ram_saturation", "target_component": "agent_worker", "start_offset_s": 15.0 + i * 18.0, "duration_s": 17.5, "intensity": min(0.96, 0.35 + i * 0.14)}
            for i in range(5)
        ]
        return engine.generate_deterministic(fatigue_steps)

    # 18_multi_wave_diurnal_chaos: dos olas de perturbación correlacionada separadas por 35s
    wave1 = engine.generate_correlated_simultaneous(
        [("cpu_saturation", "agent_worker"), ("traffic_spike", "mcp_server"), ("network_latency", "storage_sink")],
        correlation_rho=0.86,
        start_offset_s=22.0,
        base_duration_s=16.0,
    )
    wave2 = engine.generate_correlated_simultaneous(
        [("otel_collector_drop", "otel_collector"), ("rate_limit_429", "mcp_server"), ("ram_saturation", "agent_worker")],
        correlation_rho=0.90,
        start_offset_s=62.0,
        base_duration_s=18.0,
    )
    return engine.propagate_cascade_on_graph(wave1 + wave2, DEFAULT_GEAP_GRAPH, percolation_threshold=0.40)


class ChaosController:
    def __init__(
        self,
        dry_run: bool = False,
        max_cpu_intensity: float = 0.95,
        max_ram_intensity: float = 0.90,
        allow_process_kill: bool = False,
    ):
        self.dry_run = dry_run
        self.max_cpu_intensity = max_cpu_intensity
        self.max_ram_intensity = max_ram_intensity
        self.allow_process_kill = allow_process_kill
        self._abort_flag = threading.Event()
        self.execution_log: List[Dict[str, Any]] = []

    def emergency_stop(self) -> None:
        self._abort_flag.set()
        if self.dry_run:
            return
        for cmd in [
            ["pkill", "-f", "stress-ng"],
            ["tc", "qdisc", "del", "dev", "eth0", "root"],
            ["systemctl", "start", "otelcol"],
        ]:
            subprocess.run(cmd, capture_output=True, text=True)

    def simulate_dynamical_trajectory(
        self,
        architecture_id: str,
        events: List[FaultEvent],
        horizon_s: float = 120.0,
        base_rps: float = 900.0,
        seed: int = 101,
    ) -> List[Dict[str, float]]:
        prof = ARCHITECTURE_PROFILES.get(architecture_id, ARCHITECTURE_PROFILES["hybrid_log_views__w3c_full_otel__bq_pubsub"])
        rng = random.Random(seed)
        backlog = 0.0
        utilization = base_rps / prof["drain_capacity_rps"]
        series: List[Dict[str, float]] = []

        for step in range(int(horizon_s)):
            t = float(step)
            active = [e for e in events if e.start_offset_s <= t <= (e.start_offset_s + e.duration_s)]

            cpu_stress = max([e.intensity for e in active if e.fault_type == "cpu_saturation"] or [0.0])
            ram_stress = max([e.intensity for e in active if e.fault_type == "ram_saturation"] or [0.0])
            io_stress = max([e.intensity for e in active if e.fault_type == "disk_io_throttle"] or [0.0])
            gray_stress = max([e.intensity for e in active if e.fault_type == "gray_failure_brownout"] or [0.0])
            net_lat = max([e.intensity for e in active if e.fault_type == "network_latency"] or [0.0])
            pkt_loss = max([e.intensity for e in active if e.fault_type == "packet_loss"] or [0.0])
            otel_down = any(e.fault_type == "otel_collector_drop" for e in active)
            mcp_err = max([e.intensity for e in active if e.fault_type in ("mcp_interruption", "rate_limit_429")] or [0.0])
            spike_mult = max([1.0 + e.intensity * 1.8 for e in active if e.fault_type in ("traffic_spike", "event_duplication")] or [1.0])
            crash_active = any(e.fault_type == "instance_crash" for e in active)

            effective_capacity = prof["drain_capacity_rps"] * max(
                0.12,
                1.0
                - 0.55 * cpu_stress
                - 0.35 * ram_stress
                - 0.45 * io_stress * prof["io_sensitivity"]
                - 0.50 * gray_stress,
            )
            if crash_active:
                effective_capacity *= 0.25

            retry_factor = 1.0 + (1.0 - prof["retry_dampening"]) * (pkt_loss + mcp_err) * 1.65
            arrivals = base_rps * spike_mult * retry_factor * rng.uniform(0.96, 1.04)

            total_demand = arrivals + backlog
            served = min(total_demand, effective_capacity)
            backlog = max(0.0, total_demand - served)

            effective_buffer = prof["buffer_limit_events"] * max(0.25, 1.0 - 0.65 * io_stress * prof["io_sensitivity"])
            dropped_overflow = max(0.0, backlog - effective_buffer)
            if dropped_overflow > 0:
                backlog = effective_buffer

            target_u = min(0.995, (arrivals + 0.35 * backlog) / max(effective_capacity, 1.0))
            utilization = 0.65 * utilization + 0.35 * target_u

            queue_delay_ms = (backlog / max(effective_capacity, 1.0)) * 1000.0
            p95_ms = (
                (prof["base_p95_ms"] / max(0.08, 1.0 - 0.82 * utilization))
                + (net_lat * 650.0)
                + (gray_stress * 320.0)
                + queue_delay_ms
            )

            err_rate = min(
                1.0,
                (dropped_overflow / max(arrivals, 1.0))
                + (pkt_loss * 0.35)
                + (mcp_err * 0.30 * (1.0 - prof["retry_dampening"]))
                + (0.18 if crash_active else 0.0),
            )
            throughput_rps = max(0.0, served * (1.0 - err_rate))

            traces_emitted = served
            if otel_down or io_stress > 0.75:
                persistence = prof["otel_persistence_factor"] * max(0.4, 1.0 - 0.5 * io_stress * prof["io_sensitivity"])
                traces_persisted = traces_emitted * (persistence ** 3)
            else:
                traces_persisted = traces_emitted * prof["otel_persistence_factor"] * (1.0 - pkt_loss * 0.25)

            series.append({
                "t_s": t,
                "p95_ms": round(p95_ms, 2),
                "error_rate": round(err_rate, 5),
                "throughput_rps": round(throughput_rps, 2),
                "pending_backlog": round(backlog, 1),
                "traces_emitted": round(traces_emitted, 2),
                "traces_persisted": round(traces_persisted, 2),
            })

        return series


def run_paired_chaos_benchmark(
    architectures: List[str] = None,
    scenarios: List[str] = None,
    seeds: List[int] = None,
    horizon_s: float = 120.0,
    out_dir: Path = Path("reports/chaos_benchmark"),
    gcs_prefix: str = "gs://t-mobile-geap-sbox-datasets/v16_chaos_stochastic_paired_v1",
    upload_gcs: bool = True,
) -> Dict[str, Any]:
    architectures = architectures or list(ARCHITECTURE_PROFILES.keys())
    scenarios = scenarios or CHAOS_SCENARIO_CATALOG
    seeds = seeds or [101, 202, 303, 404, 505, 606, 707, 808, 909, 1010]
    out_dir.mkdir(parents=True, exist_ok=True)
    manifests_dir = out_dir / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)

    controller = ChaosController(dry_run=True)
    runs_by_arch: Dict[str, List[Dict[str, Any]]] = {a: [] for a in architectures}
    runs_by_scenario_arch: Dict[str, Dict[str, List[Dict[str, Any]]]] = {sc: {a: [] for a in architectures} for sc in scenarios}
    detailed_runs: List[Dict[str, Any]] = []

    for sc_id in scenarios:
        for seed in seeds:
            events = build_scenario_events(sc_id, seed=seed, horizon_s=horizon_s)
            manifest_path = manifests_dir / f"chaos_manifest_{sc_id}_seed_{seed}.json"
            export_scenario_manifest(events, str(manifest_path))
            schedule_dicts = [asdict(e) for e in events]

            for arch in architectures:
                ts = controller.simulate_dynamical_trajectory(arch, events, horizon_s=horizon_s, base_rps=900.0, seed=seed)
                prof = ARCHITECTURE_PROFILES.get(arch, ARCHITECTURE_PROFILES["hybrid_log_views__w3c_full_otel__bq_pubsub"])
                metrics = compute_run_resilience_metrics(
                    ts,
                    schedule_dicts,
                    infra_cost_usd_per_hour=prof["cost_usd_per_hour"],
                )
                runs_by_arch[arch].append(metrics)
                runs_by_scenario_arch[sc_id][arch].append(metrics)
                detailed_runs.append({
                    "scenario_id": sc_id,
                    "architecture_id": arch,
                    "master_seed": seed,
                    "injected_faults": len(schedule_dicts),
                    "cascade_faults": sum(1 for e in schedule_dicts if e["generation_mode"] == "cascade"),
                    "metrics": metrics,
                })

    global_pareto = compare_architectures_monte_carlo(runs_by_arch, n_boot=2000, seed=42)
    by_scenario_summary = {
        sc_id: compare_architectures_monte_carlo(arch_map, n_boot=1000, seed=42)
        for sc_id, arch_map in runs_by_scenario_arch.items()
    }

    report_payload = {
        "campaign_id": "v16_chaos_stochastic_paired_v1",
        "scenarios_evaluated": scenarios,
        "architectures_evaluated": architectures,
        "seeds_count": len(seeds),
        "total_paired_runs": len(detailed_runs),
        "pareto_resilience_ranking": global_pareto,
        "by_scenario_breakdown": by_scenario_summary,
        "detailed_runs": detailed_runs,
    }

    summary_file = out_dir / "chaos_pareto_resilience_report.json"
    summary_file.write_text(json.dumps(report_payload, indent=2), encoding="utf-8")

    gcs_synced = False
    if upload_gcs and gcs_prefix:
        r1 = subprocess.run(["gcloud", "storage", "cp", str(summary_file), f"{gcs_prefix}/reports/"], capture_output=True, text=True)
        r2 = subprocess.run(["gcloud", "storage", "cp", "-r", str(manifests_dir), f"{gcs_prefix}/"], capture_output=True, text=True)
        gcs_synced = (r1.returncode == 0 and r2.returncode == 0)

    return {
        "ok": True,
        "scenarios_count": len(scenarios),
        "total_paired_runs": len(detailed_runs),
        "gcs_prefix": gcs_prefix if gcs_synced else None,
        "pareto_resilience_ranking": global_pareto,
        "by_scenario_top_winner": {
            sc: rows[0]["architecture_id"] if rows else None
            for sc, rows in by_scenario_summary.items()
        },
    }


if __name__ == "__main__":
    print(json.dumps(run_paired_chaos_benchmark(), indent=2))
