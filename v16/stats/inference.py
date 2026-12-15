"""Descriptive statistics, effect sizes, and multiple-testing corrections."""

import math
import random
import statistics
from bisect import bisect_left, bisect_right

import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf
from scipy import stats
from statsmodels.tsa.stattools import acf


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
    """Summarize observed values; sample variance requires at least two values."""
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
        "assumptions": "descriptive statistics only; no distribution is assumed",
    }


def paired_statistics(left: list[float], right: list[float]) -> dict[str, object]:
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
        "assumptions": (
            "paired observations; Pearson describes linear association, "
            "Spearman describes monotonic rank association"
        ),
    }


def independent_effect_sizes(
    left: list[float], right: list[float]
) -> dict[str, object]:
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
        "assumptions": "independent samples; Cohen's d uses pooled sample variance",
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


def student_mean_interval(values: list[float]) -> dict[str, object]:
    """Two-sided 95% Student-t mean CI; assumes independent normal observations."""
    sample = _sample(values)
    if len(sample) < 2:
        raise ValueError("Student interval requires at least two observations")
    mean = statistics.mean(sample)
    standard_error = statistics.stdev(sample) / math.sqrt(len(sample))
    margin = float(stats.t.ppf(0.975, df=len(sample) - 1)) * standard_error
    return {
        "estimate": mean,
        "ci95": [mean - margin, mean + margin],
        "method": "student_t_mean",
        "degrees_of_freedom": len(sample) - 1,
        "assumptions": "independent normally distributed observations",
    }


def independent_tests(left: list[float], right: list[float]) -> dict[str, object]:
    """Two-sided Welch t and Mann-Whitney U tests for independent samples.

    Welch assumes independent observations and approximately normal sample
    means; Mann-Whitney tests distributional equality, not necessarily a
    difference in medians. Effect sizes are oriented left minus right.
    """
    x, y = _sample(left), _sample(right)
    if len(x) < 2 or len(y) < 2:
        raise ValueError("Both tests require at least two observations per sample")
    if statistics.variance(x) == 0 and statistics.variance(y) == 0:
        raise ValueError("Welch test is undefined when both sample variances are zero")
    welch = stats.ttest_ind(x, y, equal_var=False)
    mann_whitney = stats.mannwhitneyu(x, y, alternative="two-sided", method="auto")
    if not all(
        math.isfinite(float(value))
        for value in (
            welch.statistic,
            welch.pvalue,
            welch.df,
            mann_whitney.statistic,
            mann_whitney.pvalue,
        )
    ):
        raise ValueError("Independent test returned a non-finite result")
    return {
        "welch": {
            "statistic": float(welch.statistic),
            "p_value": float(welch.pvalue),
            "degrees_of_freedom": float(welch.df),
        },
        "mann_whitney": {
            "u": float(mann_whitney.statistic),
            "p_value": float(mann_whitney.pvalue),
            "alternative": "two-sided",
        },
        "effect_sizes": independent_effect_sizes(x, y),
        "assumptions": (
            "independent observations; Welch requires approximately normal sample "
            "means; Mann-Whitney tests equality of distributions"
        ),
    }


def outlier_diagnostics(values: list[float]) -> dict[str, object]:
    """Identify Tukey IQR and modified-Z outliers; observations are not removed."""
    sample = _sample(values)
    q1, q3 = percentile(sample, 0.25), percentile(sample, 0.75)
    iqr = q3 - q1
    median = statistics.median(sample)
    mad = statistics.median([abs(value - median) for value in sample])
    return {
        "iqr": iqr,
        "iqr_bounds": [q1 - 1.5 * iqr, q3 + 1.5 * iqr],
        "iqr_outlier_indices": [
            index
            for index, value in enumerate(sample)
            if value < q1 - 1.5 * iqr or value > q3 + 1.5 * iqr
        ],
        "mad": mad,
        "modified_z_outlier_indices": (
            [
                index
                for index, value in enumerate(sample)
                if abs(0.6744897501960817 * (value - median) / mad) > 3.5
            ]
            if mad
            else None
        ),
        "assumptions": (
            "IQR fences use linear-interpolated quartiles; modified Z assumes a "
            "meaningful nonzero MAD and is undefined when MAD is zero"
        ),
    }


def ks_goodness_of_fit(
    values: list[float], *, distribution: str, loc: float, scale: float
) -> dict[str, object]:
    """One-sample KS test against a fully specified continuous distribution.

    Parameters must be specified independently of these observations. Fitting
    them to the same data invalidates the standard KS p-value.
    """
    sample = _sample(values)
    if distribution not in {"norm", "expon", "uniform"}:
        raise ValueError("Supported KS distributions are norm, expon, and uniform")
    if not math.isfinite(loc) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("Location must be finite and scale must be positive")
    result = stats.kstest(sample, distribution, args=(loc, scale))
    return {
        "statistic": float(result.statistic),
        "p_value": float(result.pvalue),
        "distribution": distribution,
        "parameters": {"loc": loc, "scale": scale},
        "assumptions": (
            "independent observations and continuous distribution with parameters "
            "specified independently of the tested sample"
        ),
    }


def temporal_diagnostics(residuals: list[float], *, max_lag: int) -> dict[str, object]:
    """Biased ACF, Durbin-Watson and conservative first-nonpositive-lag N_eff.

    N_eff assumes a stationary series and truncates at the first nonpositive
    autocorrelation or max_lag. Negative correlations do not raise N_eff above
    the observed count. Durbin-Watson is computed on supplied residuals.
    """
    sample = _sample(residuals)
    if (
        isinstance(max_lag, bool)
        or not isinstance(max_lag, int)
        or not 1 <= max_lag < len(sample)
    ):
        raise ValueError("max_lag must be an integer from 1 to sample size minus one")
    max_abs = max(abs(value) for value in sample)
    scaled = [value / max_abs for value in sample] if max_abs else sample
    if min(sample) == max(sample):
        autocorrelations = None
        effective = None
        truncation = None
    else:
        coefficients = acf(scaled, nlags=max_lag, fft=True, adjusted=False)
        if not all(math.isfinite(float(value)) for value in coefficients):
            raise ValueError("Autocorrelation calculation returned a non-finite result")
        autocorrelations = [float(value) for value in coefficients[1:]]
        positive = []
        for coefficient in autocorrelations:
            if coefficient <= 0:
                break
            positive.append(coefficient)
        effective = len(sample) / (1 + 2 * sum(positive))
        truncation = len(positive)
    denominator = sum(value * value for value in scaled)
    durbin_watson = (
        sum((scaled[index] - scaled[index - 1]) ** 2 for index in range(1, len(scaled)))
        / denominator
        if denominator
        else None
    )
    return {
        "acf_lags_1_to_k": autocorrelations,
        "durbin_watson": durbin_watson,
        "effective_sample_size": effective,
        "positive_lags_used": truncation,
        "method": "biased_acf_first_nonpositive_truncation",
        "assumptions": (
            "stationary ordered series; N_eff truncates at first nonpositive lag "
            "or max_lag and is capped at the observed sample size"
        ),
    }


def factorial_analysis(
    cells: dict[tuple[str, str], list[float]], *, alpha: float = 0.05, seed: int = 0
) -> dict[str, object]:
    """Two-factor type-III ANOVA or Kruskal-Wallis across cells.

    Requires a complete factorial design, independent observations and at least
    three observations per cell. Shapiro-Wilk checks OLS residual normality;
    median-centered Levene checks cell homogeneity. If either is rejected,
    Kruskal-Wallis compares cell distributions but cannot test main effects or
    interaction separately. Shapiro uses a seeded subset above 5,000 residuals.
    """
    if not math.isfinite(alpha) or not 0 < alpha < 1:
        raise ValueError("alpha must be between zero and one")
    if not cells:
        raise ValueError("Factorial design must not be empty")
    for key in cells:
        if (
            not isinstance(key, tuple)
            or len(key) != 2
            or any(not isinstance(value, str) or not value for value in key)
        ):
            raise ValueError("Each cell requires two non-empty string factor levels")
    levels_a = sorted({key[0] for key in cells})
    levels_b = sorted({key[1] for key in cells})
    if len(levels_a) < 2 or len(levels_b) < 2:
        raise ValueError("Both factors require at least two levels")
    if set(cells) != {(a, b) for a in levels_a for b in levels_b}:
        raise ValueError("Factorial design must contain every combination")
    groups = {key: _sample(cells[key]) for key in sorted(cells)}
    if any(len(group) < 3 for group in groups.values()):
        raise ValueError("Each factorial cell requires at least three observations")
    frame = pd.DataFrame(
        [
            {"factor_a": a, "factor_b": b, "value": value}
            for (a, b), group in groups.items()
            for value in group
        ]
    )
    model = smf.ols("value ~ C(factor_a, Sum) * C(factor_b, Sum)", data=frame).fit()
    residuals = [float(value) for value in model.resid]
    signal_scale = max(abs(float(value)) for value in frame["value"])
    if max(residuals) - min(residuals) <= 64 * np.finfo(float).eps * signal_scale:
        raise ValueError("Factorial residuals have no measurable variation")
    normality_sample = (
        random.Random(seed).sample(residuals, 5000)
        if len(residuals) > 5000
        else residuals
    )
    normality = stats.shapiro(normality_sample)
    homogeneity = stats.levene(*groups.values(), center="median")
    if not all(
        math.isfinite(float(value))
        for value in (
            normality.statistic,
            normality.pvalue,
            homogeneity.statistic,
            homogeneity.pvalue,
        )
    ):
        raise ValueError("Factorial assumption test returned a non-finite result")
    checks = {
        "shapiro_wilk": {
            "statistic": float(normality.statistic),
            "p_value": float(normality.pvalue),
            "residuals_tested": len(normality_sample),
            "subsample_seed": seed if len(residuals) > 5000 else None,
        },
        "levene_median": {
            "statistic": float(homogeneity.statistic),
            "p_value": float(homogeneity.pvalue),
        },
    }
    valid_assumptions = normality.pvalue >= alpha and homogeneity.pvalue >= alpha
    result: dict[str, object] = {
        "alpha": alpha,
        "factor_levels": {"factor_a": levels_a, "factor_b": levels_b},
        "cell_counts": [
            {"factor_a": a, "factor_b": b, "count": len(group)}
            for (a, b), group in groups.items()
        ],
        "assumption_tests": checks,
        "assumptions": (
            "independent observations; full factorial design; ANOVA additionally "
            "assumes normal residuals and homogeneous cell variances; passing "
            "assumption tests does not establish that these assumptions hold"
        ),
    }
    if not valid_assumptions:
        test = stats.kruskal(*groups.values())
        result.update(
            method="kruskal_wallis_across_cells",
            omnibus={"statistic": float(test.statistic), "p_value": float(test.pvalue)},
            main_effects=None,
            interaction=None,
            limitation="Kruskal-Wallis across cells does not test individual factors or interaction",
        )
        return result
    table = sm.stats.anova_lm(model, typ=3)
    residual_ss = float(table.loc["Residual", "sum_sq"])
    effects = {}
    for label, term in (
        ("factor_a", "C(factor_a, Sum)"),
        ("factor_b", "C(factor_b, Sum)"),
        ("interaction", "C(factor_a, Sum):C(factor_b, Sum)"),
    ):
        row = table.loc[term]
        sum_squares = float(row["sum_sq"])
        if not all(
            math.isfinite(float(value))
            for value in (sum_squares, row["F"], row["PR(>F)"])
        ):
            raise ValueError("Factorial ANOVA returned a non-finite result")
        denominator = sum_squares + residual_ss
        effects[label] = {
            "f_statistic": float(row["F"]),
            "p_value": float(row["PR(>F)"]),
            "df": float(row["df"]),
            "partial_eta_squared": sum_squares / denominator if denominator else None,
        }
    result.update(
        method="two_way_anova_type_iii_sum_contrasts",
        effects=effects,
        residual_df=float(table.loc["Residual", "df"]),
        limitation="Interpret main effects in the context of the interaction",
    )
    return result
