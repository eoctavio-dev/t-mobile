"""Analyze observed scale curves without inventing missing measurements."""

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats
from scipy.optimize import least_squares


@dataclass(frozen=True)
class ScaleObservation:
    """One run; unobserved values stay None, never inferred from agent count."""

    run_id: str
    context: Mapping[str, str]
    simulated_agents: int
    accepted: int | None
    duration_s: float | None
    requests: int | None = None
    configured_concurrency: int | None = None
    concurrent_requests: int | None = None
    container_instances: int | None = None
    real_agents: int | None = None
    target_rps: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    cpu_utilization: float | None = None
    memory_utilization: float | None = None
    queue_depth: int | None = None
    queue_capacity: int | None = None
    correlation_rate: float | None = None
    recovery_time_s: float | None = None
    sustainable: bool | None = None


def _integer(value: object, field: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _number(value: object, field: str, *, minimum: float = 0) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
    ):
        raise ValueError(f"{field} must be finite and >= {minimum}")
    return float(value)


def _optional_number(
    value: object, field: str, *, maximum: float | None = None
) -> float | None:
    if value is None:
        return None
    result = _number(value, field)
    if maximum is not None and result > maximum:
        raise ValueError(f"{field} must be <= {maximum}")
    return result


def _measurements(run: ScaleObservation) -> dict[str, object]:
    if not isinstance(run.run_id, str) or not run.run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    _integer(run.simulated_agents, "simulated_agents", minimum=1)
    for field in (
        "requests",
        "concurrent_requests",
        "container_instances",
        "real_agents",
        "queue_depth",
    ):
        value = getattr(run, field)
        if value is not None:
            _integer(value, field, minimum=0)
    if run.queue_capacity is not None:
        _integer(run.queue_capacity, "queue_capacity", minimum=1)
    if run.configured_concurrency is not None:
        _integer(run.configured_concurrency, "configured_concurrency", minimum=1)
    if run.accepted is not None:
        _integer(run.accepted, "accepted", minimum=0)
    if (
        run.requests is not None
        and run.accepted is not None
        and run.accepted > run.requests
    ):
        raise ValueError("accepted must not exceed requests")
    duration = _optional_number(run.duration_s, "duration_s")
    if duration == 0:
        raise ValueError("duration_s must be positive")
    target = _optional_number(run.target_rps, "target_rps")
    if target == 0:
        raise ValueError("target_rps must be positive")
    latencies = {
        key: _optional_number(getattr(run, key), key)
        for key in ("p50_ms", "p95_ms", "p99_ms")
    }
    known_latencies = [value for value in latencies.values() if value is not None]
    if known_latencies != sorted(known_latencies):
        raise ValueError("Latency percentiles must be nondecreasing")
    cpu = _optional_number(run.cpu_utilization, "cpu_utilization", maximum=1)
    memory = _optional_number(run.memory_utilization, "memory_utilization", maximum=1)
    correlation = _optional_number(run.correlation_rate, "correlation_rate", maximum=1)
    recovery = _optional_number(run.recovery_time_s, "recovery_time_s")
    if run.sustainable is not None and not isinstance(run.sustainable, bool):
        raise ValueError("sustainable must be boolean or null")
    throughput = (
        run.accepted / duration
        if run.accepted is not None and duration is not None
        else None
    )
    queue_saturation = (
        run.queue_depth / run.queue_capacity
        if run.queue_depth is not None and run.queue_capacity is not None
        else None
    )
    if throughput is not None and not math.isfinite(throughput):
        raise ValueError("Derived throughput is not finite")
    if queue_saturation is not None and not math.isfinite(queue_saturation):
        raise ValueError("Derived queue saturation is not finite")
    return {
        "run_id": run.run_id,
        "simulated_agents": run.simulated_agents,
        "configured_concurrency": run.configured_concurrency,
        "concurrent_requests": run.concurrent_requests,
        "container_instances": run.container_instances,
        "real_agents": run.real_agents,
        "target_rps": target,
        "accepted": run.accepted,
        "requests": run.requests,
        "duration_s": duration,
        "throughput_rps": throughput,
        **latencies,
        "cpu_utilization": cpu,
        "memory_utilization": memory,
        "queue_depth": run.queue_depth,
        "queue_capacity": run.queue_capacity,
        "queue_saturation": queue_saturation,
        "correlation_rate": correlation,
        "recovery_time_s": recovery,
        "sustainable": run.sustainable,
    }


def _aggregate(values: list[float | None]) -> dict[str, object]:
    observed = [value for value in values if value is not None]
    return {
        "observed": len(observed),
        "missing": len(values) - len(observed),
        "mean": statistics.mean(observed) if len(observed) == len(values) else None,
    }


def _efficiency(throughput: float, baseline: float, scale: int) -> float:
    if throughput == 0:
        return 0.0
    try:
        value = math.exp(math.log(throughput) - math.log(baseline) - math.log(scale))
    except OverflowError as error:
        raise ValueError("Scale efficiency cannot be represented") from error
    if value == 0 or not math.isfinite(value):
        raise ValueError("Scale efficiency cannot be represented")
    return value


def _fit_models(levels: list[dict[str, Any]]) -> dict[str, object]:
    available = [
        level
        for level in levels
        if level["metrics"]["throughput_rps"]["mean"] is not None
    ]
    if len(available) != len(levels) or len(levels) < 2:
        return {
            "available": False,
            "reason": "At least two complete throughput levels are required",
        }
    x = np.asarray([level["simulated_agents"] for level in levels], dtype=float)
    y = np.asarray(
        [level["metrics"]["throughput_rps"]["mean"] for level in levels], dtype=float
    )
    linear = stats.linregress(x, y)
    if not all(
        math.isfinite(float(value))
        for value in (linear.slope, linear.intercept, linear.rvalue)
    ):
        raise ValueError("Linear scale model returned non-finite results")
    result: dict[str, object] = {
        "available": True,
        "linear": {
            "slope_rps_per_simulated_agent": float(linear.slope),
            "intercept_rps": float(linear.intercept),
            "r_squared": float(linear.rvalue**2),
        },
        "normalization": "Each scale level contributes its complete-sample mean equally.",
    }
    if x[0] != 1 or y[0] <= 0:
        result.update(
            amdahl=None,
            usl=None,
            nonlinear_unavailable_reason="A positive measured throughput at one simulated agent is required",
        )
        return result
    with np.errstate(over="ignore", invalid="ignore"):
        normalized = y / y[0]
    if not np.all(np.isfinite(normalized)):
        raise ValueError("Normalized throughput cannot be represented")

    def fit(parameter_count: int) -> dict[str, object]:
        if len(x) < parameter_count + 2:
            return {
                "available": False,
                "reason": f"At least {parameter_count + 2} distinct scale levels required",
            }

        def residual(parameters: np.ndarray) -> np.ndarray:
            alpha = parameters[0]
            beta = parameters[1] if parameter_count == 2 else 0
            return x / (1 + alpha * (x - 1) + beta * x * (x - 1)) - normalized

        initial = [0.1] if parameter_count == 1 else [0.1, 0.001]
        upper = [1.0] if parameter_count == 1 else [1.0, np.inf]
        solution = least_squares(
            residual, initial, bounds=(np.zeros(parameter_count), upper)
        )
        if (
            not solution.success
            or np.linalg.matrix_rank(solution.jac) < parameter_count
        ):
            raise ValueError(
                "Nonlinear scale model did not converge to identifiable parameters"
            )
        model: dict[str, object] = {
            "available": True,
            "alpha": float(solution.x[0]),
            "normalized_rmse": float(np.sqrt(np.mean(solution.fun**2))),
            "measured_baseline_rps": float(y[0]),
            "fitted_levels": len(x),
        }
        if parameter_count == 2:
            alpha, beta = map(float, solution.x)
            peak = max(1.0, math.sqrt((1 - alpha) / beta)) if beta > 0 else None
            if peak is not None and not math.isfinite(peak):
                raise ValueError("Modeled peak cannot be represented")
            model.update(
                beta=beta,
                modeled_peak_simulated_agents=peak,
                peak_outside_observed_range=bool(peak > x[-1])
                if peak is not None
                else None,
            )
        return model

    result["amdahl"] = fit(1)
    result["usl"] = fit(2)
    result["limitation"] = (
        "Nonlinear fits use alpha in [0,1] and beta >= 0; modeled peaks are not "
        "measurements of sustainable capacity or proof of causal mechanisms."
    )
    return result


def analyze_scale(
    observations: Sequence[ScaleObservation], *, elbow_fraction: float | None = None
) -> dict[str, object]:
    """Analyze one comparable series, retaining missing values and provenance.

    The optional elbow is the first observed marginal slope below the specified
    fraction of the first slope. Sustainability is an input label, not inferred.
    """
    if not observations:
        raise ValueError("At least one scale observation is required")
    if elbow_fraction is not None:
        elbow_fraction = _number(elbow_fraction, "elbow_fraction")
        if not 0 < elbow_fraction < 1:
            raise ValueError("elbow_fraction must be between zero and one")
    context = observations[0].context
    if not isinstance(context, Mapping) or any(
        not isinstance(context.get(field), str) or not context[field].strip()
        for field in ("architecture_id", "traffic_shape", "fault_mode")
    ):
        raise ValueError(
            "Context must specify architecture_id, traffic_shape and fault_mode"
        )
    if any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in context.items()
    ):
        raise ValueError("Context keys and values must be strings")
    context_complete = all(
        context[field].strip().casefold() not in {"unknown", "unobserved"}
        for field in ("architecture_id", "traffic_shape", "fault_mode")
    )
    groups: dict[int, list[dict[str, object]]] = defaultdict(list)
    seen: set[str] = set()
    for run in observations:
        if dict(run.context) != dict(context):
            raise ValueError("Scale observations must have identical context")
        values = _measurements(run)
        if run.run_id in seen:
            raise ValueError("Duplicate run_id")
        seen.add(run.run_id)
        groups[run.simulated_agents].append(values)
    metric_names = (
        "throughput_rps",
        "p50_ms",
        "p95_ms",
        "p99_ms",
        "cpu_utilization",
        "memory_utilization",
        "queue_saturation",
        "correlation_rate",
        "recovery_time_s",
    )
    levels: list[dict[str, Any]] = []
    for scale, runs in sorted(groups.items()):
        metrics = {
            name: _aggregate([run[name] for run in runs]) for name in metric_names
        }
        if not context_complete and len(runs) > 1:
            for summary in metrics.values():
                summary["mean"] = None
                summary["reason"] = "Cannot aggregate runs with unobserved context"
        levels.append({"simulated_agents": scale, "runs": runs, "metrics": metrics})
    first = levels[0]
    baseline = (
        first["metrics"]["throughput_rps"]["mean"]
        if context_complete and first["simulated_agents"] == 1
        else None
    )
    baseline_corr = (
        first["metrics"]["correlation_rate"]["mean"] if context_complete else None
    )
    previous = None
    for level in levels:
        throughput = level["metrics"]["throughput_rps"]["mean"]
        correlation = level["metrics"]["correlation_rate"]["mean"]
        level["scale_efficiency"] = (
            _efficiency(throughput, baseline, level["simulated_agents"])
            if throughput is not None and baseline is not None and baseline > 0
            else None
        )
        level["correlation_degradation_from_first"] = (
            baseline_corr - correlation
            if correlation is not None and baseline_corr is not None
            else None
        )
        level["elasticity_from_previous"] = (
            (math.log(throughput) - math.log(previous["throughput"]))
            / (math.log(level["simulated_agents"]) - math.log(previous["scale"]))
            if context_complete
            and previous is not None
            and previous["throughput"] is not None
            and previous["throughput"] > 0
            and throughput is not None
            and throughput > 0
            else None
        )
        previous = {"scale": level["simulated_agents"], "throughput": throughput}
    sustainable = [
        run
        for group in groups.values()
        for run in group
        if run["sustainable"] is True and run["throughput_rps"] is not None
    ]
    max_sustainable = (
        max(sustainable, key=lambda run: run["throughput_rps"]) if sustainable else None
    )
    elbow = None
    elbow_status = (
        "NOT_REQUESTED"
        if elbow_fraction is None
        else "CONTEXT_INCOMPLETE"
        if not context_complete
        else "INSUFFICIENT_LEVELS"
    )
    if elbow_fraction is not None and context_complete and len(levels) >= 3:
        rates = [level["metrics"]["throughput_rps"]["mean"] for level in levels]
        if all(rate is not None for rate in rates):
            slopes = [
                (rates[index] - rates[index - 1])
                / (
                    levels[index]["simulated_agents"]
                    - levels[index - 1]["simulated_agents"]
                )
                for index in range(1, len(levels))
            ]
            if slopes[0] > 0:
                elbow_status = "NOT_DETECTED"
                for index, slope in enumerate(slopes[1:], 1):
                    if slope <= slopes[0] * elbow_fraction:
                        elbow = levels[index]["simulated_agents"]
                        elbow_status = "DETECTED"
                        break
            else:
                elbow_status = "BASELINE_SLOPE_NONPOSITIVE"
        else:
            elbow_status = "MISSING_THROUGHPUT"
    return {
        "context": dict(context),
        "context_complete": context_complete,
        "levels": levels,
        "baseline_simulated_agents_for_correlation": first["simulated_agents"],
        "models": (
            _fit_models(levels)
            if context_complete
            else {"available": False, "reason": "Required context is unobserved"}
        ),
        "elbow": {
            "simulated_agents": elbow,
            "status": elbow_status,
            "marginal_slope_fraction": elbow_fraction,
            "method": "first observed marginal slope <= fraction of first slope",
        },
        "max_observed_sustainable": (
            {
                "run_id": max_sustainable["run_id"],
                "throughput_rps": max_sustainable["throughput_rps"],
                "simulated_agents": max_sustainable["simulated_agents"],
            }
            if context_complete and max_sustainable is not None
            else None
        ),
        "sustainable_comparison_status": (
            "CONTEXT_INCOMPLETE"
            if not context_complete
            else "AVAILABLE"
            if max_sustainable is not None
            else "NO_DECLARED_SUSTAINABLE_RUNS"
        ),
        "limitation": (
            "Sustainability is a caller-provided label. Context and experimental "
            "conditions are caller-declared and must be verified; correlation is not causation. "
            "Unknown fields are not inferred from simulated_agents. Aggregated "
            "percentiles are means of run-level percentiles, not pooled percentiles."
        ),
    }
