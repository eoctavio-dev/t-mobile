#!/usr/bin/env python3
import random
from typing import Any, Dict, List


def compute_run_resilience_metrics(
    time_series: List[Dict[str, float]],
    fault_schedule: List[Dict[str, Any]],
    sla_p95_ms: float = 250.0,
    sla_error_rate: float = 0.01,
    infra_cost_usd_per_hour: float = 1.25,
) -> Dict[str, Any]:
    if not time_series:
        return {}

    n = len(time_series)
    healthy_samples = [
        s for s in time_series if s["p95_ms"] <= sla_p95_ms and s["error_rate"] <= sla_error_rate
    ]
    availability = len(healthy_samples) / n

    first_fault_t = min((f["start_offset_s"] for f in fault_schedule), default=10.0)
    baseline_samples = [s for s in time_series if s["t_s"] < first_fault_t] or time_series[:5]
    base_p95 = sum(s["p95_ms"] for s in baseline_samples) / len(baseline_samples)
    base_thr = sum(s["throughput_rps"] for s in baseline_samples) / len(baseline_samples)

    peak_p95 = max(s["p95_ms"] for s in time_series)
    latency_degradation_ratio = peak_p95 / max(base_p95, 1e-3)
    min_thr = min(s["throughput_rps"] for s in time_series)
    throughput_drop_pct = max(0.0, (base_thr - min_thr) / max(base_thr, 1e-3))

    recovery_times: List[float] = []
    for f in fault_schedule:
        f_end = float(f["start_offset_s"]) + float(f["duration_s"])
        post_samples = [s for s in time_series if s["t_s"] >= f_end]
        recovered_t = None
        for s in post_samples:
            if s["p95_ms"] <= base_p95 * 1.15 and s["error_rate"] <= sla_error_rate:
                recovered_t = s["t_s"] - f_end
                break
        if recovered_t is not None:
            recovery_times.append(max(0.0, recovered_t))
        else:
            recovery_times.append(max(0.0, time_series[-1]["t_s"] - f_end))

    mttr_s = sum(recovery_times) / max(len(recovery_times), 1)

    total_emitted = sum(s.get("traces_emitted", 0.0) for s in time_series)
    total_persisted = sum(s.get("traces_persisted", 0.0) for s in time_series)
    trace_loss_rate = max(0.0, 1.0 - (total_persisted / max(total_emitted, 1.0)))

    peak_backlog = max(s.get("pending_backlog", 0.0) for s in time_series)
    final_backlog = time_series[-1].get("pending_backlog", 0.0)
    backlog_recovery_ratio = 1.0 - (final_backlog / max(peak_backlog, 1.0)) if peak_backlog > 0 else 1.0

    root_count = sum(1 for f in fault_schedule if f.get("generation_mode") != "cascade")
    cascade_count = sum(1 for f in fault_schedule if f.get("generation_mode") == "cascade")
    cascade_amplification_factor = round(cascade_count / max(root_count, 1), 4)

    duration_hours = (time_series[-1]["t_s"] - time_series[0]["t_s"] + 1.0) / 3600.0
    total_cost_usd = infra_cost_usd_per_hour * duration_hours
    successful_events = sum(s["throughput_rps"] * (1.0 - s["error_rate"]) for s in time_series)
    cost_per_10k_events = (total_cost_usd / max(successful_events, 1.0)) * 10000.0

    resilience_index = (
        0.30 * availability
        + 0.25 * (1.0 - min(1.0, trace_loss_rate))
        + 0.25 * backlog_recovery_ratio
        + 0.20 * (1.0 / (1.0 + mttr_s / 10.0))
    )

    return {
        "availability": round(availability, 4),
        "mttr_s": round(mttr_s, 3),
        "trace_loss_rate": round(trace_loss_rate, 4),
        "latency_degradation_ratio": round(latency_degradation_ratio, 3),
        "throughput_drop_pct": round(throughput_drop_pct, 4),
        "peak_backlog_events": round(peak_backlog, 1),
        "backlog_recovery_ratio": round(backlog_recovery_ratio, 4),
        "cascade_amplification_factor": cascade_amplification_factor,
        "cost_per_10k_events_usd": round(cost_per_10k_events, 5),
        "resilience_index": round(resilience_index, 4),
    }


def compare_architectures_monte_carlo(
    runs_by_arch: Dict[str, List[Dict[str, Any]]],
    n_boot: int = 2000,
    seed: int = 101,
) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    summary: List[Dict[str, Any]] = []

    for arch, runs in runs_by_arch.items():
        if not runs:
            continue

        def _ci(vals: List[float]) -> Dict[str, float]:
            m = sum(vals) / len(vals)
            if len(vals) == 1:
                return {"mean": round(m, 4), "ci95_low": round(m, 4), "ci95_high": round(m, 4)}
            boots = sorted(sum(rng.choice(vals) for _ in range(len(vals))) / len(vals) for _ in range(n_boot))
            return {
                "mean": round(m, 4),
                "ci95_low": round(boots[int(0.025 * n_boot)], 4),
                "ci95_high": round(boots[int(0.975 * n_boot)], 4),
            }

        summary.append({
            "architecture_id": arch,
            "samples": len(runs),
            "resilience_index": _ci([r["resilience_index"] for r in runs]),
            "mttr_s": _ci([r["mttr_s"] for r in runs]),
            "availability": _ci([r["availability"] for r in runs]),
            "trace_loss_rate": _ci([r["trace_loss_rate"] for r in runs]),
            "backlog_recovery_ratio": _ci([r["backlog_recovery_ratio"] for r in runs]),
            "cost_per_10k_events_usd": _ci([r["cost_per_10k_events_usd"] for r in runs]),
        })

    for item in summary:
        dominated = False
        for other in summary:
            if other is item:
                continue
            cond_ge = (
                other["resilience_index"]["mean"] >= item["resilience_index"]["mean"]
                and other["mttr_s"]["mean"] <= item["mttr_s"]["mean"]
                and other["trace_loss_rate"]["mean"] <= item["trace_loss_rate"]["mean"]
                and other["cost_per_10k_events_usd"]["mean"] <= item["cost_per_10k_events_usd"]["mean"]
            )
            cond_gt = (
                other["resilience_index"]["mean"] > item["resilience_index"]["mean"]
                or other["mttr_s"]["mean"] < item["mttr_s"]["mean"]
                or other["trace_loss_rate"]["mean"] < item["trace_loss_rate"]["mean"]
                or other["cost_per_10k_events_usd"]["mean"] < item["cost_per_10k_events_usd"]["mean"]
            )
            if cond_ge and cond_gt:
                dominated = True
                break
        item["is_pareto_optimal"] = not dominated

    return sorted(summary, key=lambda x: x["resilience_index"]["mean"], reverse=True)
