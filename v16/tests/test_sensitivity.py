import unittest

import numpy as np

from v16.sensitivity.analyzer import (
    PARAMETERS,
    monte_carlo,
    one_at_a_time,
    sobol_indices,
)

BASELINE = {
    "agents_count": 6,
    "target_rps": 1.5,
    "concurrency": 2,
    "cpu_limit": 1,
    "memory_limit": 1024,
    "network_latency_ms": 0,
    "payload_bytes": 128,
    "sampling_rate": 1,
    "batch_size": 10,
    "failure_rate": 0,
    "retry_max_attempts": 2,
    "collector_queue_size": 100,
}
BOUNDS = {name: (value, value) for name, value in BASELINE.items()}
BOUNDS["agents_count"] = (1, 11)
BOUNDS["target_rps"] = (1.0, 2.0)


def additive(values: np.ndarray) -> np.ndarray:
    return values[:, 0] + 10 * values[:, 1]


class SensitivityTests(unittest.TestCase):
    def test_oat_uses_real_integer_steps_and_reports_fixed_parameters(self) -> None:
        result = one_at_a_time(additive, BASELINE, BOUNDS, step_fraction=0.1)
        indexed = {item["parameter"]: item for item in result["sensitivities"]}
        self.assertEqual(result["baseline_result"], 21)
        self.assertAlmostEqual(indexed["agents_count"]["derivative"], 1)
        self.assertAlmostEqual(indexed["target_rps"]["derivative"], 10)
        self.assertAlmostEqual(indexed["agents_count"]["elasticity"], 6 / 21)
        self.assertTrue(indexed["agents_count"]["lower_probe"].is_integer())
        self.assertEqual(indexed["concurrency"]["status"], "FIXED")
        self.assertIsNone(indexed["concurrency"]["derivative"])

    def test_monte_carlo_is_seeded_and_matches_analytic_mean(self) -> None:
        result = monte_carlo(additive, BOUNDS, seed=7, sample_size=20000)
        self.assertEqual(
            result, monte_carlo(additive, BOUNDS, seed=7, sample_size=20000)
        )
        self.assertAlmostEqual(result["output_mean"], 21, delta=0.1)
        self.assertAlmostEqual(
            result["output_sample_stddev"], (10 + 100 / 12) ** 0.5, delta=0.1
        )
        self.assertEqual(len(result["parameters"]), 12)

    def test_sobol_additive_and_interaction_match_known_variances(self) -> None:
        additive_result = sobol_indices(additive, BOUNDS, seed=12, sample_size=32768)
        indexed = {item["parameter"]: item for item in additive_result["indices"]}
        fraction = 10 / (10 + 100 / 12)
        self.assertAlmostEqual(
            indexed["agents_count"]["first_order"], fraction, delta=0.035
        )
        self.assertAlmostEqual(
            indexed["agents_count"]["total_order"], fraction, delta=0.035
        )
        self.assertEqual(indexed["batch_size"]["first_order"], 0)
        self.assertEqual(indexed["batch_size"]["total_order"], 0)
        interaction = sobol_indices(
            lambda values: values[:, 0] * values[:, 1],
            BOUNDS,
            seed=12,
            sample_size=32768,
        )
        indexed_interaction = {
            item["parameter"]: item for item in interaction["indices"]
        }
        self.assertAlmostEqual(
            indexed_interaction["agents_count"]["first_order"],
            22.5 / (79 / 3),
            delta=0.04,
        )
        self.assertAlmostEqual(
            indexed_interaction["agents_count"]["total_order"],
            (22.5 + 10 / 12) / (79 / 3),
            delta=0.04,
        )
        self.assertEqual(
            interaction["model_evaluations"], 32768 * (len(PARAMETERS) + 2)
        )

    def test_rejects_bad_domains_and_undefined_model_results(self) -> None:
        with self.assertRaisesRegex(ValueError, "exactly the 12"):
            monte_carlo(additive, {"agents_count": (1, 2)}, seed=1, sample_size=100)
        with self.assertRaisesRegex(ValueError, "integer"):
            monte_carlo(
                additive, {**BOUNDS, "agents_count": (1.5, 11)}, seed=1, sample_size=100
            )
        with self.assertRaisesRegex(ValueError, "integer"):
            monte_carlo(
                additive,
                {**BOUNDS, "agents_count": (1, 2**53 + 1)},
                seed=1,
                sample_size=100,
            )
        with self.assertRaisesRegex(ValueError, "between zero and one"):
            monte_carlo(
                additive, {**BOUNDS, "failure_rate": (0, 1.1)}, seed=1, sample_size=100
            )
        with self.assertRaisesRegex(ValueError, "nonzero output variance"):
            sobol_indices(
                lambda values: np.ones(len(values)), BOUNDS, seed=1, sample_size=100
            )
        with self.assertRaisesRegex(ValueError, "one finite"):
            monte_carlo(
                lambda values: np.full(len(values), np.nan),
                BOUNDS,
                seed=1,
                sample_size=100,
            )
        with self.assertRaisesRegex(ValueError, "outside its bounds"):
            one_at_a_time(
                additive, {**BASELINE, "agents_count": 12}, BOUNDS, step_fraction=0.1
            )
