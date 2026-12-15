import unittest

from v16.stats.inference import (
    adjust_p_values,
    bootstrap_mean_interval,
    describe,
    independent_effect_sizes,
    paired_statistics,
    percentile,
)


class DescriptiveInferenceTests(unittest.TestCase):
    def test_descriptives_and_percentile_interpolation(self) -> None:
        summary = describe([1.0, 2.0, 2.0, 3.0])
        self.assertEqual(summary["mean"], 2.0)
        self.assertEqual(summary["median"], 2.0)
        self.assertEqual(summary["modes"], [2.0])
        self.assertAlmostEqual(summary["sample_variance"], 2 / 3)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0], 0.5), 2.5)
        self.assertIsNone(describe([1.0])["sample_variance"])

    def test_bootstrap_seed_and_constant_data(self) -> None:
        values = [1.0, 2.0, 3.0, 4.0]
        result = bootstrap_mean_interval(values, seed=7, resamples=200)
        self.assertEqual(result, bootstrap_mean_interval(values, seed=7, resamples=200))
        self.assertEqual(result["ci95"], [1.25, 3.5])
        self.assertEqual(
            bootstrap_mean_interval([5.0, 5.0], seed=7, resamples=20)["ci95"],
            [5.0, 5.0],
        )

    def test_rejects_missing_nonfinite_and_insufficient_inputs(self) -> None:
        for sample in ([], [float("nan")], [float("inf")], [True]):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                describe(sample)
        with self.assertRaises(ValueError):
            bootstrap_mean_interval([1.0], seed=1)
        with self.assertRaises(ValueError):
            percentile([1.0], 1.1)

    def test_paired_statistics_handle_ties_and_constant_samples(self) -> None:
        result = paired_statistics([1, 2, 2, 3], [4, 3, 3, 2])
        self.assertAlmostEqual(result["sample_covariance"], -2 / 3)
        self.assertAlmostEqual(result["pearson"], -1.0)
        self.assertAlmostEqual(result["spearman"], -1.0)
        constant = paired_statistics([1, 1], [1, 2])
        self.assertEqual(constant["sample_covariance"], 0)
        self.assertIsNone(constant["pearson"])
        self.assertIsNone(constant["spearman"])
        with self.assertRaises(ValueError):
            paired_statistics([1, 2], [1])

    def test_effect_sizes_include_ties_and_undefined_pooled_sd(self) -> None:
        result = independent_effect_sizes([1, 2, 3], [2, 3, 4])
        self.assertAlmostEqual(result["cohens_d"], -1)
        self.assertAlmostEqual(result["cliffs_delta"], -5 / 9)
        constant = independent_effect_sizes([1, 1], [2, 2])
        self.assertIsNone(constant["cohens_d"])
        self.assertEqual(constant["cliffs_delta"], -1)
        with self.assertRaises(ValueError):
            independent_effect_sizes([1], [2, 3])

    def test_p_adjustment_preserves_order_and_handles_ties(self) -> None:
        values = [0.01, 0.04, 0.03, 0.002]
        for method, expected in (
            ("holm", [0.03, 0.06, 0.06, 0.008]),
            ("benjamini_hochberg", [0.02, 0.04, 0.04, 0.008]),
        ):
            result = adjust_p_values(values, method=method)
            for actual, expected_value in zip(result, expected, strict=True):
                self.assertAlmostEqual(actual, expected_value)
        self.assertEqual(adjust_p_values([0.05, 0.05], method="holm"), [0.1, 0.1])
        self.assertEqual(adjust_p_values([], method="holm"), [])
        for values in ([1.1], [float("nan")], [True]):
            with self.subTest(values=values), self.assertRaises(ValueError):
                adjust_p_values(values, method="holm")
        with self.assertRaises(ValueError):
            adjust_p_values([], method="unknown")
