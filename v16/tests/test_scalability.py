import math
import unittest
from dataclasses import replace

from v16.scalability.saturation import ScaleObservation, analyze_scale

CONTEXT = {
    "architecture_id": "synthetic_test",
    "traffic_shape": "uniform_steady",
    "fault_mode": "none",
}


def observation(scale: int, throughput: float, **overrides: object) -> ScaleObservation:
    return ScaleObservation(
        run_id=f"synthetic_test-{scale}",
        context=CONTEXT,
        simulated_agents=scale,
        accepted=round(throughput * 10000),
        duration_s=10000,
        **overrides,
    )


class ScalabilityTests(unittest.TestCase):
    def test_supports_simulated_scales_through_15000_and_beyond(self) -> None:
        alpha, beta = 0.01, 0.000001
        scales = [1, 1000, 5000, 15000, 20000]
        runs = [
            observation(
                scale,
                100 * scale / (1 + alpha * (scale - 1) + beta * scale * (scale - 1)),
            )
            for scale in scales
        ]
        result = analyze_scale(runs)
        self.assertEqual(
            [level["simulated_agents"] for level in result["levels"]], scales
        )
        self.assertAlmostEqual(result["models"]["usl"]["alpha"], alpha, places=5)
        self.assertAlmostEqual(result["models"]["usl"]["beta"], beta, places=8)
        self.assertIsNone(result["levels"][-1]["runs"][0]["real_agents"])

    def test_measured_metrics_fit_and_observed_sustainability(self) -> None:
        scales = [1, 2, 4, 8]
        alpha, beta = 0.08, 0.02
        runs = [
            observation(
                scale,
                100 * scale / (1 + alpha * (scale - 1) + beta * scale * (scale - 1)),
                concurrent_requests=scale,
                real_agents=5,
                p50_ms=10,
                p95_ms=20,
                p99_ms=30,
                cpu_utilization=0.5,
                memory_utilization=0.6,
                queue_depth=5,
                queue_capacity=10,
                correlation_rate=1.0 - 0.01 * scale,
                recovery_time_s=3,
                sustainable=scale == 4,
            )
            for scale in scales
        ]
        result = analyze_scale(runs, elbow_fraction=0.5)
        levels = result["levels"]
        self.assertEqual(levels[0]["metrics"]["throughput_rps"]["mean"], 100)
        self.assertAlmostEqual(levels[1]["scale_efficiency"], 0.892857, places=5)
        expected_elasticity = math.log(
            levels[1]["metrics"]["throughput_rps"]["mean"] / 100
        ) / math.log(2)
        self.assertAlmostEqual(
            levels[1]["elasticity_from_previous"], expected_elasticity
        )
        self.assertAlmostEqual(levels[2]["correlation_degradation_from_first"], 0.03)
        self.assertEqual(levels[0]["metrics"]["queue_saturation"]["mean"], 0.5)
        self.assertEqual(levels[0]["runs"][0]["real_agents"], 5)
        self.assertIsNone(levels[0]["runs"][0]["container_instances"])
        self.assertEqual(result["elbow"]["simulated_agents"], 4)
        self.assertEqual(result["max_observed_sustainable"]["simulated_agents"], 4)
        self.assertAlmostEqual(result["models"]["usl"]["alpha"], alpha, places=4)
        self.assertAlmostEqual(result["models"]["usl"]["beta"], beta, places=4)
        self.assertAlmostEqual(
            result["models"]["usl"]["modeled_peak_simulated_agents"],
            math.sqrt((1 - alpha) / beta),
            places=3,
        )

    def test_missing_baseline_and_measurements_are_not_invented(self) -> None:
        runs = [
            observation(2, 100),
            observation(4, 200),
        ]
        result = analyze_scale(runs, elbow_fraction=0.5)
        self.assertTrue(result["models"]["available"])
        self.assertIsNone(result["models"]["amdahl"])
        self.assertIn(
            "one simulated agent", result["models"]["nonlinear_unavailable_reason"]
        )
        self.assertIsNone(result["levels"][0]["scale_efficiency"])
        self.assertIsNone(result["levels"][0]["runs"][0]["real_agents"])
        self.assertIsNone(result["levels"][0]["metrics"]["cpu_utilization"]["mean"])
        self.assertIsNone(result["max_observed_sustainable"])
        self.assertEqual(result["elbow"]["status"], "INSUFFICIENT_LEVELS")
        incomplete = replace(
            observation(1, 100), run_id="synthetic_test-missing", duration_s=None
        )
        mixed = analyze_scale([observation(1, 100), incomplete, observation(2, 200)])
        self.assertIsNone(mixed["levels"][0]["metrics"]["throughput_rps"]["mean"])
        self.assertEqual(mixed["levels"][0]["metrics"]["throughput_rps"]["missing"], 1)
        self.assertFalse(mixed["models"]["available"])

    def test_rejects_mixed_context_invalid_observations_and_duplicate_runs(
        self,
    ) -> None:
        first = observation(1, 100)
        with self.assertRaisesRegex(ValueError, "identical context"):
            analyze_scale(
                [
                    first,
                    replace(
                        observation(2, 100),
                        context={**CONTEXT, "fault_mode": "load_coupled"},
                    ),
                ]
            )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            analyze_scale([first, first])
        for field, value in (
            ("simulated_agents", 0),
            ("accepted", -1),
            ("duration_s", 0),
            ("cpu_utilization", 1.1),
            ("correlation_rate", float("nan")),
            ("sustainable", "yes"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                analyze_scale([replace(first, **{field: value})])
        with self.assertRaisesRegex(ValueError, "nondecreasing"):
            analyze_scale([replace(first, p50_ms=30, p99_ms=10)])
        with self.assertRaisesRegex(ValueError, "accepted"):
            analyze_scale([replace(first, requests=1)])

    def test_unobserved_context_blocks_cross_scale_conclusions(self) -> None:
        context = {**CONTEXT, "fault_mode": "UNOBSERVED"}
        runs = [
            replace(observation(1, 100), context=context, sustainable=True),
            replace(observation(2, 200), context=context),
        ]
        result = analyze_scale(runs, elbow_fraction=0.5)
        self.assertFalse(result["context_complete"])
        self.assertEqual(result["levels"][0]["metrics"]["throughput_rps"]["mean"], 100)
        self.assertIsNone(result["levels"][1]["elasticity_from_previous"])
        self.assertIsNone(result["levels"][1]["scale_efficiency"])
        self.assertFalse(result["models"]["available"])
        self.assertEqual(result["elbow"]["status"], "CONTEXT_INCOMPLETE")
        self.assertIsNone(result["max_observed_sustainable"])
        duplicate_scale = replace(runs[0], run_id="synthetic_test-another")
        repeated = analyze_scale([runs[0], duplicate_scale])
        self.assertIsNone(repeated["levels"][0]["metrics"]["throughput_rps"]["mean"])
        self.assertEqual(repeated["levels"][0]["runs"][0]["throughput_rps"], 100)
