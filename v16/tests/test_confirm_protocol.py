import unittest
from dataclasses import replace

from scipy import stats

from v16.validation.confirm_protocol import (
    Observation,
    PairedComparison,
    RankedScenario,
    build_confirmatory_plan,
    compare_paired,
    promotion_decisions,
    repetition_decision,
)


class ConfirmatoryPlanTests(unittest.TestCase):
    def test_selects_controls_fresh_seeds_and_reproducible_order(self) -> None:
        ranking = [
            RankedScenario(
                "arch",
                f"scenario-{index}",
                float(index),
                {"fault_mode": "none" if index == 0 else "load_coupled"},
            )
            for index in range(10)
        ]
        options = {
            "metric": "latency_ms",
            "higher_is_better": False,
            "historical_seeds": {1, 2, 3},
            "plan_seed": 42,
            "repetitions": 2,
        }
        plan = build_confirmatory_plan(ranking, **options)
        self.assertEqual(
            plan, build_confirmatory_plan(list(reversed(ranking)), **options)
        )
        selected = plan["selected_scenarios"]
        self.assertEqual(
            [item["scenario_id"] for item in selected if "top_3" in item["roles"]],
            ["scenario-0", "scenario-1", "scenario-2"],
        )
        self.assertEqual(
            [item["scenario_id"] for item in selected if "bottom_3" in item["roles"]],
            ["scenario-7", "scenario-8", "scenario-9"],
        )
        self.assertEqual(
            [
                item["scenario_id"]
                for item in selected
                if "middle_40_60" in item["roles"]
            ],
            ["scenario-4", "scenario-5"],
        )
        runs = plan["runs"]
        groups = {}
        for run in runs:
            self.assertEqual(run["campaign_phase"], "confirmatory")
            self.assertNotIn(run["seed"], options["historical_seeds"])
            groups.setdefault((run["scenario_id"], run["repetition"]), []).append(run)
        self.assertEqual(len(groups), 16)
        self.assertEqual(len({group[0]["seed"] for group in groups.values()}), 16)
        for group in groups.values():
            self.assertEqual(len({run["seed"] for run in group}), 1)
            self.assertTrue(any(run["control"] for run in group))
            for run in group:
                if run["control"]:
                    self.assertEqual(run["configuration"]["fault_mode"], "none")
        self.assertEqual(len({run["experiment_id"] for run in runs}), len(runs))
        expanded = build_confirmatory_plan(ranking, **{**options, "repetitions": 3})
        expanded_by_key = {
            (run["scenario_id"], run["repetition"], run["variant"]): run
            for run in expanded["runs"]
        }
        for run in runs:
            later = expanded_by_key[
                (run["scenario_id"], run["repetition"], run["variant"])
            ]
            self.assertEqual(run["seed"], later["seed"])
            self.assertEqual(run["experiment_id"], later["experiment_id"])

    def test_rejects_missing_seed_provenance_and_invalid_ranking(self) -> None:
        ranking = [
            RankedScenario("a", str(i), float(i), {"fault_mode": "none"})
            for i in range(6)
        ]
        options = {
            "metric": "p95",
            "higher_is_better": False,
            "historical_seeds": {4},
            "plan_seed": 5,
            "repetitions": 1,
        }
        with self.assertRaisesRegex(ValueError, "Historical seeds"):
            build_confirmatory_plan(ranking, **{**options, "historical_seeds": set()})
        with self.assertRaisesRegex(ValueError, "exploratory"):
            build_confirmatory_plan(
                [replace(ranking[0], campaign_phase="confirmatory"), *ranking[1:]],
                **options,
            )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            build_confirmatory_plan([ranking[0], ranking[0], *ranking[2:]], **options)
        with self.assertRaisesRegex(ValueError, "fault_mode"):
            build_confirmatory_plan(
                [replace(ranking[0], configuration={}), *ranking[1:]], **options
            )

    def test_adaptive_precision_requires_independent_non_degenerate_samples(
        self,
    ) -> None:
        options = {"epsilon": 0.1, "min_repetitions": 3, "max_repetitions": 5}
        self.assertEqual(
            repetition_decision([1, 2], [1, 2], **options)["status"], "NEEDS_MORE"
        )
        precise = repetition_decision([99, 100, 101], [1, 2, 3], **options)
        self.assertEqual(precise["status"], "CONVERGED")
        zero_mean = repetition_decision([-1, 0, 1, -1, 1], [1, 2, 3, 4, 5], **options)
        self.assertEqual(zero_mean["status"], "MAX_REPETITIONS")
        self.assertIsNone(zero_mean["relative_ci_width"])
        constant = repetition_decision([5, 5, 5], [1, 2, 3], **options)
        self.assertEqual(constant["status"], "NEEDS_MORE")
        self.assertFalse(constant["variation_observed"])
        with self.assertRaisesRegex(ValueError, "distinct seed"):
            repetition_decision([1, 2, 3], [1, 1, 2], **options)


class ConfirmatoryComparisonTests(unittest.TestCase):
    def observations(self) -> tuple[list[Observation], list[Observation]]:
        historical = []
        confirmation = []
        for index in range(8):
            conditions = {
                "architecture_id": "arch",
                "scenario_id": f"scenario-{index}",
                "traffic_shape": f"shape-{index}",
                "agents_count": 1000,
            }
            historical.append(
                Observation(
                    str(index), index + 10, float(index), conditions, "exploratory"
                )
            )
            confirmation.append(
                Observation(
                    str(index),
                    index + 100,
                    float(index + 2 + index % 2),
                    conditions,
                    "confirmatory",
                )
            )
        return historical, confirmation

    def test_matched_comparison_and_promotion_gate(self) -> None:
        old, new = self.observations()
        result = compare_paired(
            "synthetic_test",
            old,
            new,
            metric="latency",
            pairing_basis="matched shape",
            historical_seeds={row.seed_id for row in old},
        )
        expected = stats.ttest_rel(
            [item.value for item in new], [item.value for item in old]
        )
        self.assertAlmostEqual(result.p_value, expected.pvalue)
        self.assertEqual(result.mean_difference, 2.5)
        family = promotion_decisions(
            [result],
            minimum_effect=0.5,
            higher_is_better=True,
            fixed_horizon_confirmed=True,
        )
        self.assertTrue(family[0]["promotable"])
        opposite = promotion_decisions(
            [result],
            minimum_effect=0.5,
            higher_is_better=False,
            fixed_horizon_confirmed=True,
        )
        self.assertFalse(opposite[0]["promotable"])
        adaptive = promotion_decisions(
            [result],
            minimum_effect=0.5,
            higher_is_better=True,
            fixed_horizon_confirmed=False,
        )
        self.assertFalse(adaptive[0]["promotable"])
        threshold = PairedComparison(
            "threshold", "latency", "arch", 8, 1.0, 2.0, 0.05, "matched block"
        )
        self.assertFalse(
            promotion_decisions(
                [threshold],
                minimum_effect=0.5,
                higher_is_better=True,
                fixed_horizon_confirmed=True,
            )[0]["promotable"]
        )
        comparisons = [
            PairedComparison(
                "first", "latency", "a", 8, 1.0, 1.0, 0.03, "matched block"
            ),
            PairedComparison(
                "second", "latency", "b", 8, 1.0, 1.0, 0.04, "matched block"
            ),
        ]
        self.assertFalse(
            any(
                decision["promotable"]
                for decision in promotion_decisions(
                    comparisons,
                    minimum_effect=0.5,
                    higher_is_better=True,
                    fixed_horizon_confirmed=True,
                )
            )
        )

    def test_rejects_unmatched_blocks_or_reused_seeds(self) -> None:
        old, new = self.observations()
        with self.assertRaisesRegex(ValueError, "independent"):
            compare_paired(
                "x",
                old,
                [replace(new[0], seed_id=old[0].seed_id), *new[1:]],
                metric="latency",
                pairing_basis="block",
                historical_seeds={row.seed_id for row in old},
            )
        with self.assertRaisesRegex(ValueError, "independent"):
            compare_paired(
                "x",
                old,
                new,
                metric="latency",
                pairing_basis="block",
                historical_seeds={*(row.seed_id for row in old), new[0].seed_id},
            )
        with self.assertRaisesRegex(ValueError, "identical controlled"):
            compare_paired(
                "x",
                old,
                [
                    replace(new[0], conditions={**new[0].conditions, "different": 1}),
                    *new[1:],
                ],
                metric="latency",
                pairing_basis="block",
                historical_seeds={row.seed_id for row in old},
            )
        with self.assertRaisesRegex(ValueError, "matching paired"):
            compare_paired(
                "x",
                old,
                new[:-1],
                metric="latency",
                pairing_basis="block",
                historical_seeds={row.seed_id for row in old},
            )
        with self.assertRaisesRegex(ValueError, "pairing basis"):
            compare_paired(
                "x",
                old,
                new,
                metric="latency",
                pairing_basis="",
                historical_seeds={row.seed_id for row in old},
            )

    def test_synthetic_plan_to_confirmatory_decision(self) -> None:
        ranking = [
            RankedScenario("arch", f"s{i}", float(i), {"fault_mode": "none"})
            for i in range(6)
        ]
        plan = build_confirmatory_plan(
            ranking,
            metric="synthetic_metric",
            higher_is_better=True,
            historical_seeds=set(range(1, 7)),
            plan_seed=7,
            repetitions=1,
        )
        historical = []
        confirmation = []
        for run in plan["runs"]:
            index = int(run["scenario_id"][1:])
            conditions = {"architecture_id": "arch", "scenario_id": run["scenario_id"]}
            historical.append(
                Observation(str(index), index + 1, index, conditions, "exploratory")
            )
            confirmation.append(
                Observation(
                    str(index),
                    run["seed"],
                    index + 2 + index % 2,
                    conditions,
                    "confirmatory",
                )
            )
        evidence = compare_paired(
            "synthetic_test",
            historical,
            confirmation,
            metric="synthetic_metric",
            pairing_basis="prespecified synthetic scenario",
            historical_seeds=set(range(1, 7)),
        )
        decision = promotion_decisions(
            [evidence],
            minimum_effect=0.5,
            higher_is_better=True,
            fixed_horizon_confirmed=True,
        )
        self.assertTrue(decision[0]["promotable"])
        self.assertEqual(decision[0]["pairs"], 6)
