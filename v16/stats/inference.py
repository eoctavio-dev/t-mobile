"""Descriptive statistics, effect sizes, and multiple-testing corrections."""

import math
import random
import statistics
from bisect import bisect_left, bisect_right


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


def paired_statistics(left: list[float], right: list[float]) -> dict[str, float | None]:
    """Sample covariance and Pearson/Spearman correlations of paired observations.

    Spearman uses average ranks for ties. Correlation is undefined for a
    constant input; covariance and correlation need at least two pairs.
    """
    x, y = _sample(left), _sample(right)
    if len(x) != len(y) or len(x) < 2:
        raise ValueError("At least two paired observations of equal length required")

    def rank(values: list[float]) -> list[float]:
        ordered = sorted(enumerate(values), key=lambda item: item[1])
        ranks = [0.0] * len(values)
        start = 0
        while start < len(ordered):
            end = start + 1
            while end < len(ordered) and ordered[end][1] == ordered[start][1]:
                end += 1
            average_rank = (start + 1 + end) / 2
            for index in range(start, end):
                ranks[ordered[index][0]] = average_rank
            start = end
        return ranks

    def correlation(a: list[float], b: list[float]) -> float | None:
        if min(a) == max(a) or min(b) == max(b):
            return None
        return statistics.correlation(a, b)

    return {
        "sample_covariance": statistics.covariance(x, y),
        "pearson": correlation(x, y),
        "spearman": correlation(rank(x), rank(y)),
    }


def independent_effect_sizes(
    left: list[float], right: list[float]
) -> dict[str, float | None]:
    """Cohen's d with pooled sample SD and Cliff's delta, left minus right.

    Cohen's d assumes independent samples and a meaningful pooled SD. It is
    undefined when the pooled SD is zero. Cliff's delta counts ties as zero.
    """
    x, y = _sample(left), _sample(right)
    if len(x) < 2 or len(y) < 2:
        raise ValueError("Effect sizes require at least two observations per sample")
    pooled_variance = (
        (len(x) - 1) * statistics.variance(x) + (len(y) - 1) * statistics.variance(y)
    ) / (len(x) + len(y) - 2)
    pooled_sd = math.sqrt(pooled_variance)
    ordered_y = sorted(y)
    difference = sum(
        bisect_left(ordered_y, value) - (len(y) - bisect_right(ordered_y, value))
        for value in x
    )
    return {
        "cohens_d": (statistics.mean(x) - statistics.mean(y)) / pooled_sd
        if pooled_sd
        else None,
        "cliffs_delta": difference / (len(x) * len(y)),
    }


def adjust_p_values(values: list[float], *, method: str) -> list[float]:
    """Adjust a family of p-values using Holm or Benjamini-Hochberg.

    Holm controls family-wise error under arbitrary dependence. Standard
    Benjamini-Hochberg FDR control assumes independence or suitable positive
    dependence. Returned values preserve the input ordering.
    """
    if method not in {"holm", "benjamini_hochberg"}:
        raise ValueError("Unknown multiple-testing method")
    if not values:
        return []
    probabilities = _sample(values)
    if any(value < 0 or value > 1 for value in probabilities):
        raise ValueError("P-values must be between zero and one")
    ordered = sorted(enumerate(probabilities), key=lambda item: item[1])
    total = len(ordered)
    result = [0.0] * total
    if method == "holm":
        previous = 0.0
        for index, (original, value) in enumerate(ordered):
            previous = min(1.0, max(previous, (total - index) * value))
            result[original] = previous
    else:
        previous = 1.0
        for index in range(total - 1, -1, -1):
            original, value = ordered[index]
            previous = min(previous, total * value / (index + 1))
            result[original] = previous
    return result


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
