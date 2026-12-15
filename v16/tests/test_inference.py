import unittest

from v16.stats.inference import bootstrap_mean_interval, describe, percentile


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
