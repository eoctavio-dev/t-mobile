import unittest

from v16.architectures.catalog import Architecture
from v16.architectures.comparator import Experiment, compare_architectures

CONTROLS = {
    "agents_count": 1000,
    "concurrency": 40,
    "target_rps": 75.0,
    "traffic_shape": "uniform_steady",
    "fault_mode": "none",
}
LEFT = Architecture("centralized_sinks", "single_event_loop")
RIGHT = Architecture("hybrid_log_views", "single_event_loop")


def experiment(
    run_id: str,
    architecture: Architecture,
    latency: float | None,
    controls: dict[str, object] | None = None,
) -> Experiment:
    return Experiment(
        run_id,
        architecture,
        dict(CONTROLS) if controls is None else controls,
        {"p95_ms": latency},
    )


class ArchitectureComparisonTests(unittest.TestCase):
    def test_comparison_uses_observed_runs_with_matching_controls(self) -> None:
        left = [experiment("1", LEFT, 100), experiment("2", LEFT, 120)]
        right = [experiment("1", RIGHT, 80), experiment("2", RIGHT, 100)]
        result = compare_architectures(left, right, metrics=["p95_ms"])
        metric = result["metrics"]["p95_ms"]
        self.assertEqual(metric["status"], "COMPARABLE")
        self.assertEqual(metric["left"]["mean"], 110)
        self.assertEqual(metric["right"]["mean"], 90)
        self.assertEqual(metric["right_minus_left"], -20)
        self.assertEqual(result["left_run_ids"], ["1", "2"])
        self.assertEqual(result["right_run_ids"], ["1", "2"])
        self.assertIn("do not establish", result["limitation"])

    def test_every_control_must_be_present_valid_and_equal(self) -> None:
        left = [experiment("1", LEFT, 100)]
        alternatives = {
            "agents_count": 1001,
            "concurrency": 41,
            "target_rps": 76.0,
            "traffic_shape": "sawtooth_ramp",
            "fault_mode": "load_coupled",
        }
        for field, value in alternatives.items():
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, field):
                    compare_architectures(
                        left,
                        [experiment("2", RIGHT, 100, {**CONTROLS, field: value})],
                        metrics=["p95_ms"],
                    )
                missing = {
                    key: value for key, value in CONTROLS.items() if key != field
                }
                with self.assertRaisesRegex(ValueError, field):
                    compare_architectures(
                        left, [experiment("2", RIGHT, 100, missing)], metrics=["p95_ms"]
                    )
        for field, invalid in (
            ("agents_count", True),
            ("concurrency", 0),
            ("target_rps", float("nan")),
            ("traffic_shape", ""),
            ("fault_mode", None),
            ("fault_mode", "UNOBSERVED"),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                compare_architectures(
                    left,
                    [experiment("2", RIGHT, 100, {**CONTROLS, field: invalid})],
                    metrics=["p95_ms"],
                )

    def test_missing_metrics_do_not_produce_a_comparison(self) -> None:
        result = compare_architectures(
            [experiment("1", LEFT, 100), experiment("2", LEFT, None)],
            [experiment("1", RIGHT, 80)],
            metrics=["p95_ms"],
        )
        metric = result["metrics"]["p95_ms"]
        self.assertEqual(metric["status"], "MISSING_OBSERVATIONS")
        self.assertEqual(metric["left"]["missing"], 1)
        self.assertIsNone(metric["right_minus_left"])
        with self.assertRaisesRegex(ValueError, "Missing metric field"):
            compare_architectures(
                [Experiment("1", LEFT, CONTROLS, {})],
                [experiment("2", RIGHT, 80)],
                metrics=["p95_ms"],
            )

    def test_duplicate_runs_invalid_metrics_and_architectures_rejected(self) -> None:
        valid = experiment("1", LEFT, 100)
        with self.assertRaisesRegex(ValueError, "unique"):
            compare_architectures(
                [valid, valid], [experiment("2", RIGHT, 80)], metrics=["p95_ms"]
            )
        with self.assertRaisesRegex(ValueError, "finite"):
            compare_architectures(
                [valid], [experiment("2", RIGHT, float("inf"))], metrics=["p95_ms"]
            )
        with self.assertRaisesRegex(ValueError, "must differ"):
            compare_architectures([valid], [valid], metrics=["p95_ms"])
        with self.assertRaisesRegex(ValueError, "Unknown telemetry topology"):
            Architecture("nonexistent", "single_event_loop")
        with self.assertRaisesRegex(ValueError, "Unknown runtime model"):
            Architecture("direct_export", "nonexistent")
