"""OAT, Monte Carlo and Saltelli sensitivity for independent input bounds."""

import math
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np
from numpy.typing import NDArray

PARAMETERS = (
    "agents_count",
    "target_rps",
    "concurrency",
    "cpu_limit",
    "memory_limit",
    "network_latency_ms",
    "payload_bytes",
    "sampling_rate",
    "batch_size",
    "failure_rate",
    "retry_max_attempts",
    "collector_queue_size",
)

INTEGER_PARAMETERS = {
    "agents_count",
    "concurrency",
    "payload_bytes",
    "batch_size",
    "retry_max_attempts",
    "collector_queue_size",
}
POSITIVE_PARAMETERS = {
    "agents_count",
    "target_rps",
    "concurrency",
    "cpu_limit",
    "memory_limit",
    "batch_size",
    "collector_queue_size",
}
PROBABILITY_PARAMETERS = {"sampling_rate", "failure_rate"}
Model = Callable[[NDArray[np.float64]], NDArray[np.float64]]
Bounds = Mapping[str, tuple[float, float]]


def _number(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _value(value: object, name: str) -> float:
    if name in INTEGER_PARAMETERS and isinstance(value, int) and value > 2**53:
        raise ValueError(f"{name} must be an exactly representable integer")
    result = _number(value, name)
    if result < 0 or (name in POSITIVE_PARAMETERS and result == 0):
        raise ValueError(f"{name} is outside its non-negative/positive domain")
    if name in PROBABILITY_PARAMETERS and result > 1:
        raise ValueError(f"{name} must be between zero and one")
    if name in INTEGER_PARAMETERS and (not result.is_integer() or result > 2**53):
        raise ValueError(f"{name} must be an exactly representable integer")
    return result


def _bounds(bounds: Bounds) -> dict[str, tuple[float, float]]:
    if set(bounds) != set(PARAMETERS):
        raise ValueError("Bounds must contain exactly the 12 required parameters")
    result = {}
    for name in PARAMETERS:
        limits = bounds[name]
        if not isinstance(limits, (tuple, list)) or len(limits) != 2:
            raise ValueError(f"{name} must have lower and upper bounds")
        lower, upper = _value(limits[0], name), _value(limits[1], name)
        if lower > upper:
            raise ValueError(f"{name} lower bound exceeds upper bound")
        result[name] = (lower, upper)
    return result


def _model(model: Model, inputs: NDArray[np.float64]) -> NDArray[np.float64]:
    result = np.asarray(model(inputs.copy()), dtype=float)
    if result.shape != (len(inputs),) or not np.all(np.isfinite(result)):
        raise ValueError("Model must return one finite numeric value per input row")
    return result


def _seed_and_size(seed: int, sample_size: int) -> None:
    if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if (
        isinstance(sample_size, bool)
        or not isinstance(sample_size, int)
        or sample_size < 2
    ):
        raise ValueError("sample_size must be an integer >= 2")


def _sample(
    rng: np.random.Generator, bounds: dict[str, tuple[float, float]], size: int
) -> NDArray[np.float64]:
    values = np.empty((size, len(PARAMETERS)), dtype=float)
    for index, name in enumerate(PARAMETERS):
        lower, upper = bounds[name]
        if lower == upper:
            values[:, index] = lower
        elif name in INTEGER_PARAMETERS:
            values[:, index] = rng.integers(int(lower), int(upper) + 1, size=size)
        else:
            values[:, index] = rng.uniform(lower, upper, size=size)
    return values


def _metadata(bounds: dict[str, tuple[float, float]]) -> dict[str, object]:
    return {
        "parameters": [
            {
                "name": name,
                "lower": bounds[name][0],
                "upper": bounds[name][1],
                "distribution": (
                    "fixed"
                    if bounds[name][0] == bounds[name][1]
                    else "discrete_uniform"
                    if name in INTEGER_PARAMETERS
                    else "continuous_uniform"
                ),
            }
            for name in PARAMETERS
        ],
        "assumptions": (
            "independent inputs with the specified distributions; deterministic model; "
            "input bounds must describe feasible combinations"
        ),
    }


def one_at_a_time(
    model: Model,
    baseline: Mapping[str, float],
    bounds: Bounds,
    *,
    step_fraction: float,
) -> dict[str, Any]:
    """Finite-difference local sensitivity; integer parameters stay integral."""
    limits = _bounds(bounds)
    if set(baseline) != set(PARAMETERS):
        raise ValueError("Baseline must contain exactly the 12 required parameters")
    fraction = _number(step_fraction, "step_fraction")
    if not 0 < fraction <= 1:
        raise ValueError("step_fraction must be in (0, 1]")
    base = np.empty(len(PARAMETERS), dtype=float)
    probes: list[NDArray[np.float64]] = []
    details = []
    for index, name in enumerate(PARAMETERS):
        value = _value(baseline[name], name)
        lower, upper = limits[name]
        if not lower <= value <= upper:
            raise ValueError(f"{name} baseline is outside its bounds")
        base[index] = value
    for index, name in enumerate(PARAMETERS):
        lower, upper = limits[name]
        width = upper - lower
        step = (
            max(1, round(width * fraction))
            if name in INTEGER_PARAMETERS and width
            else width * fraction
        )
        low_value, high_value = (
            max(lower, base[index] - step),
            min(upper, base[index] + step),
        )
        low_probe, high_probe = base.copy(), base.copy()
        low_probe[index], high_probe[index] = low_value, high_value
        probes.extend([low_probe, high_probe])
        details.append((name, float(low_value), float(high_value)))
    output = _model(model, np.vstack([base, *probes]))
    baseline_result = float(output[0])
    results = []
    for index, (name, lower, upper) in enumerate(details):
        low_result, high_result = (
            float(output[1 + 2 * index]),
            float(output[2 + 2 * index]),
        )
        derivative = (
            (high_result - low_result) / (upper - lower) if upper != lower else None
        )
        elasticity = (
            derivative * float(base[index]) / baseline_result
            if derivative is not None and baseline_result != 0
            else None
        )
        if derivative is not None and not math.isfinite(derivative):
            raise ValueError(f"{name} derivative is not finite")
        if elasticity is not None and not math.isfinite(elasticity):
            raise ValueError(f"{name} elasticity is not finite")
        results.append(
            {
                "parameter": name,
                "lower_probe": lower,
                "upper_probe": upper,
                "lower_result": low_result,
                "upper_result": high_result,
                "derivative": derivative,
                "elasticity": elasticity,
                "status": "FIXED" if upper == lower else "ESTIMATED",
            }
        )
    return {
        "method": "one_at_a_time_finite_difference",
        "baseline_result": baseline_result,
        "step_fraction": fraction,
        "sensitivities": results,
        **_metadata(limits),
    }


def monte_carlo(
    model: Model, bounds: Bounds, *, seed: int, sample_size: int
) -> dict[str, Any]:
    """Propagate independent uniform input uncertainty through a supplied model."""
    limits = _bounds(bounds)
    _seed_and_size(seed, sample_size)
    rng = np.random.default_rng(seed)
    values = _model(model, _sample(rng, limits, sample_size))
    output_mean = float(np.mean(values))
    output_stddev = float(np.std(values, ddof=1))
    lower = float(np.quantile(values, 0.025))
    upper = float(np.quantile(values, 0.975))
    if not all(
        math.isfinite(value) for value in (output_mean, output_stddev, lower, upper)
    ):
        raise ValueError("Monte Carlo summary is not finite")
    return {
        "method": "independent_uniform_monte_carlo",
        "seed": seed,
        "sample_size": sample_size,
        "rng_algorithm": type(rng.bit_generator).__name__,
        "numpy_version": np.__version__,
        "output_mean": output_mean,
        "output_sample_stddev": output_stddev,
        "output_percentile_95_interval": [lower, upper],
        **_metadata(limits),
    }


def sobol_indices(
    model: Model, bounds: Bounds, *, seed: int, sample_size: int
) -> dict[str, Any]:
    """Saltelli first-order and Jansen total-order estimates, without clipping."""
    limits = _bounds(bounds)
    _seed_and_size(seed, sample_size)
    rng = np.random.default_rng(seed)
    matrix_a, matrix_b = (
        _sample(rng, limits, sample_size),
        _sample(rng, limits, sample_size),
    )
    output_a, output_b = _model(model, matrix_a), _model(model, matrix_b)
    pooled = np.concatenate((output_a, output_b))
    center, variance = float(np.mean(pooled)), float(np.var(pooled))
    if not math.isfinite(variance) or variance <= 0:
        raise ValueError("Sobol indices require finite nonzero output variance")
    indices = []
    for column, name in enumerate(PARAMETERS):
        matrix_ab = matrix_a.copy()
        matrix_ab[:, column] = matrix_b[:, column]
        output_ab = _model(model, matrix_ab)
        s1 = float(np.mean((output_b - center) * (output_ab - output_a)) / variance)
        st = float(np.mean((output_a - output_ab) ** 2) / (2 * variance))
        if not math.isfinite(s1) or not math.isfinite(st):
            raise ValueError(f"{name} Sobol estimate is not finite")
        indices.append({"parameter": name, "first_order": s1, "total_order": st})
    return {
        "method": "saltelli_first_order_jansen_total_order",
        "seed": seed,
        "sample_size": sample_size,
        "rng_algorithm": type(rng.bit_generator).__name__,
        "numpy_version": np.__version__,
        "model_evaluations": sample_size * (len(PARAMETERS) + 2),
        "output_variance": variance,
        "indices": indices,
        "limitation": (
            "Finite-sample estimates are not clipped and may lie outside [0,1]; "
            "check convergence with additional samples and seeds."
        ),
        **_metadata(limits),
    }
