"""Descriptive statistics and reproducible percentile-bootstrap intervals."""

import math
import random
import statistics


def _sample(values: list[float]) -> list[float]:
    if not values:
        raise ValueError("At least one observation is required")
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        for value in values
    ):
        raise ValueError("Observations must be finite numbers")
    return [float(value) for value in values]


def percentile(values: list[float], q: float) -> float:
    """Linear interpolation between adjacent order statistics, with q in [0, 1]."""
    sample = sorted(_sample(values))
    if not math.isfinite(q) or not 0 <= q <= 1:
        raise ValueError("Percentile must be between zero and one")
    index = (len(sample) - 1) * q
    lower, upper = math.floor(index), math.ceil(index)
    return sample[lower] + (sample[upper] - sample[lower]) * (index - lower)


def describe(values: list[float]) -> dict[str, object]:
    """Summarize observations; sample variance is undefined for fewer than two."""
    sample = _sample(values)
    variance = statistics.variance(sample) if len(sample) >= 2 else None
    return {
        "count": len(sample),
        "mean": statistics.mean(sample),
        "median": statistics.median(sample),
        "modes": statistics.multimode(sample),
        "sample_variance": variance,
        "sample_stddev": math.sqrt(variance) if variance is not None else None,
        "percentiles": {
            "p50": percentile(sample, 0.50),
            "p90": percentile(sample, 0.90),
            "p95": percentile(sample, 0.95),
            "p99": percentile(sample, 0.99),
        },
        "percentile_method": "linear_order_statistics",
    }


def bootstrap_mean_interval(
    values: list[float], *, seed: int, resamples: int = 2000
) -> dict[str, object]:
    """Percentile CI for the mean, assuming independent exchangeable observations."""
    sample = _sample(values)
    if len(sample) < 2:
        raise ValueError("Bootstrap requires at least two observations")
    if isinstance(resamples, bool) or not isinstance(resamples, int) or resamples < 2:
        raise ValueError("Bootstrap requires at least two resamples")
    rng = random.Random(seed)
    means = [
        statistics.mean(rng.choices(sample, k=len(sample))) for _ in range(resamples)
    ]
    return {
        "estimate": statistics.mean(sample),
        "ci95": [percentile(means, 0.025), percentile(means, 0.975)],
        "method": "percentile_bootstrap_mean",
        "resamples": resamples,
        "seed": seed,
        "assumptions": "independent exchangeable observations",
    }
