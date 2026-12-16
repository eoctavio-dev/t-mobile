"""Pareto and bootstrap robustness on comparable measured experiments."""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from v16.architectures.comparator import validate_controls

MINIMIZE = (
    "http_p95_ms",
    "cost_usd",
    "correlation_gap",
    "cpu_utilization",
    "memory_utilization",
    "deploy_duration_s",
)
MAXIMIZE = ("throughput_rps", "availability")
OBJECTIVES = MINIMIZE + MAXIMIZE
PROPORTIONS = {
    "correlation_gap",
    "cpu_utilization",
    "memory_utilization",
    "availability",
}


@dataclass(frozen=True)
class Measurement:
    """One observed run; unavailable metrics must be explicitly None."""

    run_id: str
    http_p95_ms: float | None
    cost_usd: float | None
    correlation_rate: float | None
    cpu_utilization: float | None
    memory_utilization: float | None
    deploy_duration_s: float | None
    throughput_rps: float | None
    accepted: int | None
    requests: int | None


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    controls: Mapping[str, object]
    measurements: Sequence[Measurement]


def _number(value: object, name: str, *, maximum: float | None = None) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a non-negative finite number")
    result = float(value)
    if maximum is not None and result > maximum:
        raise ValueError(f"{name} must be <= {maximum}")
    return result


def _values(measurement: Measurement) -> tuple[dict[str, float], list[str]]:
    if not isinstance(measurement.run_id, str) or not measurement.run_id.strip():
        raise ValueError("Every measurement needs a run_id")
    values: dict[str, float] = {}
    missing = []
    for metric in (
        "http_p95_ms",
        "cost_usd",
        "cpu_utilization",
        "memory_utilization",
        "deploy_duration_s",
        "throughput_rps",
    ):
        value = getattr(measurement, metric)
        if value is None:
            missing.append(metric)
        else:
            values[metric] = _number(
                value, metric, maximum=1 if metric in PROPORTIONS else None
            )
    if measurement.correlation_rate is None:
        missing.append("correlation_gap")
    else:
        values["correlation_gap"] = 1 - _number(
            measurement.correlation_rate, "correlation_rate", maximum=1
        )
    for field in ("accepted", "requests"):
        value = getattr(measurement, field)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise ValueError(f"{field} must be a non-negative integer")
    if measurement.requests == 0:
        raise ValueError("requests must be positive to calculate availability")
    if measurement.accepted is None or measurement.requests is None:
        missing.append("availability")
    else:
        if measurement.accepted > measurement.requests:
            raise ValueError("accepted must not exceed requests")
        values["availability"] = measurement.accepted / measurement.requests
    return values, missing


def _feasibility(
    values: Mapping[str, float], slos: Mapping[str, float]
) -> tuple[bool, list[str]]:
    violations = [
        name
        for name, threshold in slos.items()
        if (values[name] > threshold if name in MINIMIZE else values[name] < threshold)
    ]
    return not violations, violations


def _front(vectors: Mapping[str, Mapping[str, float]]) -> dict[str, object]:
    dominators: dict[str, list[str]] = {}
    for name, values in vectors.items():
        dominating = []
        for other, candidate in vectors.items():
            if other == name:
                continue
            no_worse = all(candidate[key] <= values[key] for key in MINIMIZE) and all(
                candidate[key] >= values[key] for key in MAXIMIZE
            )
            strictly_better = any(
                candidate[key] < values[key] for key in MINIMIZE
            ) or any(candidate[key] > values[key] for key in MAXIMIZE)
            if no_worse and strictly_better:
                dominating.append(other)
        dominators[name] = sorted(dominating)
    return {
        "non_dominated": sorted(
            name for name, items in dominators.items() if not items
        ),
        "dominated_by": dominators,
    }


def optimize(
    candidates: Sequence[Candidate],
    *,
    slos: Mapping[str, float],
    seed: int,
    bootstrap_samples: int,
    weights: Mapping[str, float] | None = None,
    weight_rationale: str | None = None,
) -> dict[str, Any]:
    """Compare complete candidates; bootstrap treats runs as independent replicates.

    SLO thresholds are upper bounds for minimized metrics and lower bounds for
    maximized metrics. Correlation gap is a proxy, not measured physical loss.
    """
    if not candidates:
        raise ValueError("At least one candidate is required")
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if (
        isinstance(bootstrap_samples, bool)
        or not isinstance(bootstrap_samples, int)
        or bootstrap_samples < 2
    ):
        raise ValueError("bootstrap_samples must be an integer >= 2")
    if any(name not in OBJECTIVES for name in slos):
        raise ValueError("SLOs contain an unknown objective")
    thresholds = {
        name: _number(value, name, maximum=1 if name in PROPORTIONS else None)
        for name, value in slos.items()
    }
    checked_weights = None
    if weights is not None:
        if not isinstance(weight_rationale, str) or not weight_rationale.strip():
            raise ValueError("Scalar weights require a non-empty weight_rationale")
        if set(weights) != set(OBJECTIVES):
            raise ValueError("Scalar weights must explicitly cover every objective")
        checked_weights = {name: _number(weights[name], name) for name in OBJECTIVES}
        total_weight = math.fsum(checked_weights.values())
        if not math.isfinite(total_weight) or total_weight <= 0:
            raise ValueError("Scalar weights must have a positive finite sum")
    elif weight_rationale is not None:
        raise ValueError("weight_rationale requires scalar weights")
    ids = [candidate.candidate_id for candidate in candidates]
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(
        set(ids)
    ) != len(ids):
        raise ValueError("Candidate IDs must be non-empty and unique")
    reference = validate_controls(candidates[0].controls)
    output = []
    ordinary: dict[str, dict[str, float]] = {}
    robust: dict[str, dict[str, float]] = {}
    for candidate in candidates:
        if validate_controls(candidate.controls) != reference:
            raise ValueError("All candidate workload controls must match")
        if not candidate.measurements:
            raise ValueError("Each candidate requires at least one measurement")
        run_ids: set[str] = set()
        missing_by_run = {}
        values = []
        for run in candidate.measurements:
            row, missing = _values(run)
            if run.run_id in run_ids:
                raise ValueError("Duplicate run_id within a candidate")
            run_ids.add(run.run_id)
            if missing:
                missing_by_run[run.run_id] = missing
            else:
                values.append((run.run_id, [row[name] for name in OBJECTIVES]))
        entry: dict[str, Any] = {
            "candidate_id": candidate.candidate_id,
            "run_ids": sorted(run_ids),
            "missing_by_run": missing_by_run,
        }
        if missing_by_run:
            entry["status"] = "MISSING_DATA"
            entry["robustness_status"] = "MISSING_DATA"
            output.append(entry)
            continue
        matrix = np.asarray([row for _, row in sorted(values)], dtype=float)
        means = np.mean(matrix, axis=0)
        if not np.all(np.isfinite(means)):
            raise ValueError("Candidate mean is not finite")
        point = {name: float(means[index]) for index, name in enumerate(OBJECTIVES)}
        feasible, violations = _feasibility(point, thresholds)
        entry.update(
            status="FEASIBLE"
            if feasible and thresholds
            else "UNCONSTRAINED"
            if feasible
            else "INFEASIBLE",
            objectives=point,
            slo_violations=violations,
        )
        if feasible:
            ordinary[candidate.candidate_id] = point
        if len(matrix) < 2:
            entry["robustness_status"] = "INSUFFICIENT_REPLICATES"
        else:
            material = json.dumps(
                [seed, candidate.candidate_id], ensure_ascii=True
            ).encode("utf-8")
            candidate_seed = int.from_bytes(
                hashlib.sha256(material).digest()[:16], "big"
            )
            rng = np.random.Generator(np.random.PCG64(candidate_seed))
            indices = rng.integers(
                0, len(matrix), size=(bootstrap_samples, len(matrix))
            )
            resampled_means = np.mean(matrix[indices], axis=1)
            if not np.all(np.isfinite(resampled_means)):
                raise ValueError("Bootstrap means are not finite")
            worst = {
                name: float(
                    np.quantile(
                        resampled_means[:, index], 0.95 if name in MINIMIZE else 0.05
                    )
                )
                for index, name in enumerate(OBJECTIVES)
            }
            robust_feasible, robust_violations = _feasibility(worst, thresholds)
            entry.update(
                robustness_status=(
                    "INFEASIBLE_POINT_ESTIMATE"
                    if not feasible
                    else "INFEASIBLE"
                    if not robust_feasible
                    else "FEASIBLE"
                    if thresholds
                    else "UNCONSTRAINED"
                ),
                bootstrap_worst=worst,
                robust_slo_violations=robust_violations,
            )
            if feasible and robust_feasible:
                robust[candidate.candidate_id] = worst
        output.append(entry)

    scores = None
    score_ranges = None
    if checked_weights is not None:
        scores = {}
        if ordinary:
            ranges = {
                name: (
                    min(row[name] for row in ordinary.values()),
                    max(row[name] for row in ordinary.values()),
                )
                for name in OBJECTIVES
            }
            score_ranges = ranges
            weight_sum = math.fsum(checked_weights.values())
            for candidate_id, row in ordinary.items():
                components = []
                for name in OBJECTIVES:
                    low, high = ranges[name]
                    component = (
                        0.0
                        if high == low
                        else (
                            (row[name] - low) / (high - low)
                            if name in MINIMIZE
                            else (high - row[name]) / (high - low)
                        )
                    )
                    components.append(component * (checked_weights[name] / weight_sum))
                scores[candidate_id] = math.fsum(components)
    return {
        "controls": reference,
        "objectives": {"minimize": MINIMIZE, "maximize": MAXIMIZE},
        "slo_thresholds": thresholds,
        "candidates": sorted(output, key=lambda item: item["candidate_id"]),
        "pareto": _front(ordinary),
        "robust_pareto": _front(robust),
        "robustness_excluded": sorted(set(ids) - set(robust)),
        "bootstrap": {
            "seed": seed,
            "resamples": bootstrap_samples,
            "worst_percentiles": {"minimize": 95, "maximize": 5},
            "rng": "PCG64",
            "numpy_version": np.__version__,
            "assumptions": "independent representative run-level replicates",
        },
        "weighted_scores": scores,
        "score_normalization": (
            {
                "method": "min_max_over_slo_feasible_candidates",
                "ranges": score_ranges,
                "lower_score_is_better": True,
            }
            if checked_weights is not None
            else None
        ),
        "weights": checked_weights,
        "weight_rationale": weight_rationale,
        "limitations": (
            "Correlation gap is a proxy, not confirmed telemetry loss; availability "
            "is the mean of per-run accepted/requests, not measured uptime. "
            "Mean p95 is not a pooled percentile. Cost/time bases and all additional "
            "experimental conditions require external validation."
        ),
    }
