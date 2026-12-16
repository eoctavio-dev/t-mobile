import unittest
from dataclasses import replace

from v16.optimization.pareto import OBJECTIVES, Candidate, Measurement, optimize

CONTROLS = {
    "agents_count": 1000,
    "concurrency": 40,
    "target_rps": 75.0,
    "traffic_shape": "uniform_steady",
    "fault_mode": "none",
}


def measurement(
    run_id: str,
    *,
    latency: float = 100,
    cost: float | None = 1,
    correlation: float = 0.9,
    cpu: float = 0.2,
    memory: float = 0.3,
    deployment: float = 10,
    throughput: float = 100,
    accepted: int = 90,
    requests: int = 100,
) -> Measurement:
    return Measurement(
        run_id,
        latency,
        cost,
        correlation,
        cpu,
        memory,
        deployment,
        throughput,
        accepted,
        requests,
    )


def candidate(name: str, run: Measurement, *, count: int = 3) -> Candidate:
    return Candidate(
        name,
        CONTROLS,
        [replace(run, run_id=f"synthetic_test-{index}") for index in range(count)],
    )


class ParetoOptimizationTests(unittest.TestCase):
    def test_front_excludes_infeasible_and_incomplete_candidates(self) -> None:
        candidates = [
            candidate("a", measurement("x")),
            candidate(
                "b",
                measurement(
                    "x",
                    latency=120,
                    cost=2,
                    correlation=0.8,
                    cpu=0.3,
                    memory=0.4,
                    deployment=20,
                    throughput=80,
                    accepted=80,
                ),
            ),
            candidate("c", measurement("x", latency=80, cost=3)),
            candidate("infeasible", measurement("x", latency=200)),
            candidate("missing", measurement("x", cost=None)),
        ]
        result = optimize(
            candidates, slos={"http_p95_ms": 150}, seed=4, bootstrap_samples=128
        )
        self.assertEqual(result["pareto"]["non_dominated"], ["a", "c"])
        self.assertEqual(result["pareto"]["dominated_by"]["b"], ["a"])
        self.assertEqual(result["robust_pareto"]["non_dominated"], ["a", "c"])
        indexed = {item["candidate_id"]: item for item in result["candidates"]}
        self.assertEqual(indexed["infeasible"]["status"], "INFEASIBLE")
        self.assertEqual(indexed["missing"]["status"], "MISSING_DATA")
        self.assertIn(
            "cost_usd", indexed["missing"]["missing_by_run"]["synthetic_test-0"]
        )
        self.assertEqual(indexed["a"]["objectives"]["availability"], 0.9)
        self.assertAlmostEqual(indexed["a"]["objectives"]["correlation_gap"], 0.1)
        self.assertEqual(result["robustness_excluded"], ["infeasible", "missing"])

    def test_bootstrap_worst_case_and_insufficient_replicates(self) -> None:
        volatile = Candidate(
            "volatile",
            CONTROLS,
            [measurement("a", latency=50), measurement("b", latency=150)],
        )
        single = candidate("single", measurement("x"), count=1)
        result = optimize(
            [volatile, single],
            slos={"http_p95_ms": 130},
            seed=2,
            bootstrap_samples=512,
        )
        entries = {item["candidate_id"]: item for item in result["candidates"]}
        self.assertEqual(entries["volatile"]["status"], "FEASIBLE")
        self.assertEqual(entries["volatile"]["robustness_status"], "INFEASIBLE")
        self.assertEqual(entries["volatile"]["bootstrap_worst"]["http_p95_ms"], 150)
        self.assertEqual(
            entries["single"]["robustness_status"], "INSUFFICIENT_REPLICATES"
        )
        self.assertEqual(result["robust_pareto"]["non_dominated"], [])
        reversed_input = replace(
            volatile, measurements=list(reversed(volatile.measurements))
        )
        repeated = optimize(
            [single, reversed_input],
            slos={"http_p95_ms": 130},
            seed=2,
            bootstrap_samples=512,
        )
        self.assertEqual(result["candidates"], repeated["candidates"])

    def test_scalar_weights_require_rationale_and_explicit_objectives(self) -> None:
        candidates = [
            candidate("a", measurement("x")),
            candidate("b", measurement("x", latency=120, cost=2)),
        ]
        weights = dict.fromkeys(OBJECTIVES, 1.0)
        with self.assertRaisesRegex(ValueError, "weight_rationale"):
            optimize(candidates, slos={}, seed=1, bootstrap_samples=20, weights=weights)
        result = optimize(
            candidates,
            slos={},
            seed=1,
            bootstrap_samples=20,
            weights=weights,
            weight_rationale="synthetic test priorities",
        )
        self.assertLess(result["weighted_scores"]["a"], result["weighted_scores"]["b"])
        self.assertTrue(result["score_normalization"]["lower_score_is_better"])
        with self.assertRaisesRegex(ValueError, "every objective"):
            optimize(
                candidates,
                slos={},
                seed=1,
                bootstrap_samples=20,
                weights={"http_p95_ms": 1.0},
                weight_rationale="synthetic test priorities",
            )

    def test_invalid_inputs_and_mismatched_controls_are_rejected(self) -> None:
        valid = candidate("a", measurement("x"))
        with self.assertRaisesRegex(ValueError, "controls must match"):
            optimize(
                [
                    valid,
                    Candidate("b", {**CONTROLS, "concurrency": 41}, valid.measurements),
                ],
                slos={},
                seed=1,
                bootstrap_samples=20,
            )
        for invalid in (
            replace(measurement("x"), requests=0),
            replace(measurement("x"), accepted=101),
            replace(measurement("x"), cpu_utilization=float("nan")),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                optimize(
                    [candidate("a", invalid)], slos={}, seed=1, bootstrap_samples=20
                )

    def test_equal_candidates_remain_nondominated_and_availability_slo_is_enforced(
        self,
    ) -> None:
        equal = [
            candidate("a", measurement("x")),
            candidate("b", measurement("x")),
            candidate("unavailable", measurement("x", accepted=50)),
        ]
        result = optimize(
            equal, slos={"availability": 0.8}, seed=3, bootstrap_samples=32
        )
        self.assertEqual(result["pareto"]["non_dominated"], ["a", "b"])
        entries = {item["candidate_id"]: item for item in result["candidates"]}
        self.assertEqual(entries["unavailable"]["status"], "INFEASIBLE")
