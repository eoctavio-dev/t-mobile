import json
import random
import unittest

from scipy import stats
from statsmodels.stats.multitest import multipletests

from v16.stats.inference import (
    adjust_p_values,
    factorial_analysis,
    independent_tests,
    ks_goodness_of_fit,
    outlier_diagnostics,
    paired_statistics,
    student_mean_interval,
    temporal_diagnostics,
)


class ExtendedInferenceTests(unittest.TestCase):
    def test_student_and_independent_tests_match_reference_values(self) -> None:
        interval = student_mean_interval([1, 2, 3, 4, 5])
        self.assertAlmostEqual(interval["ci95"][0], 1.0367568385)
        self.assertAlmostEqual(interval["ci95"][1], 4.9632431615)
        tests = independent_tests([1, 2, 3, 4, 5], [2, 4, 6, 8, 10])
        self.assertAlmostEqual(tests["welch"]["statistic"], -1.8973665961)
        self.assertAlmostEqual(tests["welch"]["p_value"], 0.1075311949)
        self.assertEqual(tests["mann_whitney"]["u"], 5)
        self.assertAlmostEqual(tests["mann_whitney"]["p_value"], 0.1412381639)
        with self.assertRaises(ValueError):
            independent_tests([1, 1], [2, 2])
        with self.assertRaises(ValueError):
            student_mean_interval([1])

    def test_outliers_and_goodness_of_fit_handle_degenerate_inputs(self) -> None:
        outliers = outlier_diagnostics([1, 2, 3, 4, 100])
        self.assertEqual(outliers["iqr_outlier_indices"], [4])
        self.assertEqual(outliers["modified_z_outlier_indices"], [4])
        self.assertIsNone(
            outlier_diagnostics([1, 1, 1, 2])["modified_z_outlier_indices"]
        )
        result = ks_goodness_of_fit(
            [0.1, 0.4, 0.8], distribution="uniform", loc=0, scale=1
        )
        self.assertAlmostEqual(result["statistic"], 4 / 15)
        self.assertAlmostEqual(result["p_value"], 0.952)
        with self.assertRaises(ValueError):
            ks_goodness_of_fit([1, 2], distribution="norm", loc=0, scale=0)

    def test_acf_durbin_watson_and_effective_size(self) -> None:
        result = temporal_diagnostics([1, 2, 3, 4, 5], max_lag=2)
        self.assertAlmostEqual(result["acf_lags_1_to_k"][0], 0.4)
        self.assertAlmostEqual(result["acf_lags_1_to_k"][1], -0.1)
        self.assertAlmostEqual(result["durbin_watson"], 4 / 55)
        self.assertAlmostEqual(result["effective_sample_size"], 25 / 9)
        scaled = temporal_diagnostics([1e300, 2e300, 3e300, 4e300, 5e300], max_lag=2)
        self.assertAlmostEqual(scaled["durbin_watson"], result["durbin_watson"])
        self.assertAlmostEqual(
            scaled["effective_sample_size"], result["effective_sample_size"]
        )
        self.assertIsNone(temporal_diagnostics([0, 0], max_lag=1)["durbin_watson"])
        self.assertIsNone(
            temporal_diagnostics([1, 1], max_lag=1)["effective_sample_size"]
        )
        with self.assertRaises(ValueError):
            temporal_diagnostics([1, 2], max_lag=2)

    def test_factorial_anova_and_nonparametric_fallback(self) -> None:
        residuals = [-1.4, -0.8, -0.2, 0.2, 0.8, 1.4]
        cells = {
            (a, b): [
                value + int(a) * 2 + int(b) * 3 + int(a) * int(b) * 2
                for value in residuals
            ]
            for a in ("0", "1")
            for b in ("0", "1")
        }
        anova = factorial_analysis(cells, alpha=0.01)
        self.assertEqual(anova["method"], "two_way_anova_type_iii_sum_contrasts")
        self.assertEqual(
            anova["factor_levels"], {"factor_a": ["0", "1"], "factor_b": ["0", "1"]}
        )
        self.assertAlmostEqual(
            anova["effects"]["interaction"]["f_statistic"], 5.68181818
        )
        self.assertAlmostEqual(
            anova["effects"]["interaction"]["partial_eta_squared"], 0.221238938
        )
        fallback = factorial_analysis(cells, alpha=0.2)
        self.assertEqual(fallback["method"], "kruskal_wallis_across_cells")
        self.assertIsNone(fallback["interaction"])
        self.assertIsNone(fallback["main_effects"])
        json.dumps(anova, allow_nan=False)
        json.dumps(fallback, allow_nan=False)
        del cells[("1", "1")]
        with self.assertRaisesRegex(ValueError, "every combination"):
            factorial_analysis(cells)

    def test_factorial_is_scale_aware_and_rejects_constant_residuals(self) -> None:
        residuals = [-1.4, -0.8, -0.2, 0.2, 0.8, 1.4]
        cells = {
            (a, b): [1e-12 * (value + int(a) + int(b)) for value in residuals]
            for a in ("0", "1")
            for b in ("0", "1")
        }
        self.assertEqual(
            factorial_analysis(cells, alpha=0.01)["method"],
            "two_way_anova_type_iii_sum_contrasts",
        )
        for key in cells:
            cells[key] = [float(int(key[0]) + int(key[1]))] * 3
        with self.assertRaisesRegex(ValueError, "no measurable variation"):
            factorial_analysis(cells)

    def test_heterogeneous_factorial_uses_cell_omnibus(self) -> None:
        residuals = [
            -2.4, -1.7, -1.2, -0.8, -0.5, -0.3, -0.2, -0.1,
            0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 1.7, 2.4,
        ]  # fmt: skip
        cells = {
            (a, b): [v * (10 if a == "1" else 1) + int(b) for v in residuals]
            for a in ("0", "1")
            for b in ("0", "1")
        }
        result = factorial_analysis(cells)
        self.assertLess(result["assumption_tests"]["levene_median"]["p_value"], 0.05)
        self.assertEqual(result["method"], "kruskal_wallis_across_cells")
        self.assertIsNone(result["interaction"])
        self.assertAlmostEqual(
            result["omnibus"]["p_value"], stats.kruskal(*cells.values()).pvalue
        )

    def test_rank_and_multiplicity_match_reference_library(self) -> None:
        rng = random.Random(42)
        left = [rng.randrange(6) for _ in range(80)]
        right = [rng.randrange(6) for _ in range(80)]
        result = paired_statistics(left, right)
        self.assertAlmostEqual(
            result["spearman"], stats.spearmanr(left, right).statistic
        )
        p_values = [0.0, 0.05, 0.05, 1.0] + [rng.random() for _ in range(50)]
        for method, reference in (
            ("holm", "holm"),
            ("benjamini_hochberg", "fdr_bh"),
        ):
            expected = multipletests(p_values, method=reference)[1]
            actual = adjust_p_values(p_values, method=method)
            for value, reference_value in zip(actual, expected, strict=True):
                self.assertAlmostEqual(value, reference_value)
