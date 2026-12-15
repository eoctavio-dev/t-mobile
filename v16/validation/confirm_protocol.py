"""Plan independent confirmation and gate promotion on matched evidence."""

import hashlib
import json
import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from scipy import stats

from v16.stats.inference import adjust_p_values, student_mean_interval


@dataclass(frozen=True)
class RankedScenario:
    architecture_id: str
    scenario_id: str
    score: float
    configuration: Mapping[str, object]
    campaign_phase: str = "exploratory"


@dataclass(frozen=True)
class Observation:
    """One explicitly matched block; conditions exclude the random seed."""

    pair_id: str
    seed_id: int
    value: float
    conditions: Mapping[str, object]
    campaign_phase: str


@dataclass(frozen=True)
class PairedComparison:
    comparison_id: str
    metric: str
    architecture_id: str
    pairs: int
    mean_difference: float
    cohens_dz: float
    p_value: float
    pairing_basis: str


def _finite(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _seed(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Seeds must be non-negative integers")
    return value


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def build_confirmatory_plan(
    ranking: Sequence[RankedScenario],
    *,
    metric: str,
    higher_is_better: bool,
    historical_seeds: set[int],
    plan_seed: int,
    repetitions: int,
) -> dict[str, Any]:
    """Select extremes and middle ranks, then randomize fresh-seed runs.

    Each scenario and its fault-free control share a new seed per repetition;
    seeds are distinct across repetitions and scenarios and absent from the
    supplied complete historical seed set. No campaign is executed.
    """
    if len(ranking) < 6:
        raise ValueError("At least six ranked scenarios are required")
    if not isinstance(metric, str) or not metric.strip():
        raise ValueError("A ranking metric is required")
    if not isinstance(higher_is_better, bool):
        raise TypeError("higher_is_better must be boolean")
    if (
        isinstance(repetitions, bool)
        or not isinstance(repetitions, int)
        or repetitions < 1
    ):
        raise ValueError("repetitions must be a positive integer")
    _seed(plan_seed)
    used = {_seed(seed) for seed in historical_seeds}
    if not used:
        raise ValueError("Historical seeds are required to establish independence")
    keys: set[tuple[str, str]] = set()
    for item in ranking:
        if item.campaign_phase != "exploratory":
            raise ValueError("Ranking must contain exploratory observations only")
        if (
            not isinstance(item.architecture_id, str)
            or not item.architecture_id
            or not isinstance(item.scenario_id, str)
            or not item.scenario_id
        ):
            raise ValueError("Architecture and scenario IDs are required")
        _finite(item.score, "score")
        if not isinstance(item.configuration, Mapping):
            raise TypeError("Scenario configuration must be a mapping")
        fault_mode = item.configuration.get("fault_mode")
        if not isinstance(fault_mode, str) or not fault_mode:
            raise ValueError("Every scenario must specify fault_mode")
        _canonical(dict(item.configuration))
        key = (item.architecture_id, item.scenario_id)
        if key in keys:
            raise ValueError("Duplicate architecture and scenario in ranking")
        keys.add(key)

    ordered = sorted(
        ranking,
        key=lambda item: (
            -float(item.score) if higher_is_better else float(item.score),
            item.architecture_id,
            item.scenario_id,
        ),
    )
    rng = random.Random(plan_seed)
    runs: list[dict[str, object]] = []
    selected = []
    for index, item in enumerate(ordered):
        roles = []
        if index < 3:
            roles.append("top_3")
        if index >= len(ordered) - 3:
            roles.append("bottom_3")
        if 0.4 <= index / (len(ordered) - 1) <= 0.6:
            roles.append("middle_40_60")
        if not roles:
            continue
        selected.append(
            {
                "architecture_id": item.architecture_id,
                "scenario_id": item.scenario_id,
                "score": item.score,
                "roles": roles,
            }
        )
        for repetition in range(repetitions):
            seed_input = {
                "plan_seed": plan_seed,
                "architecture_id": item.architecture_id,
                "scenario_id": item.scenario_id,
                "repetition": repetition,
            }
            collision = 0
            while True:
                digest = hashlib.sha256(
                    _canonical({**seed_input, "collision": collision}).encode("utf-8")
                ).digest()
                seed = int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)
                if seed not in used:
                    break
                collision += 1
            used.add(seed)
            configuration = dict(item.configuration)
            variants = [("observed", configuration)]
            if configuration["fault_mode"] != "none":
                variants.append(("control", {**configuration, "fault_mode": "none"}))
            for variant, config in variants:
                identity = {
                    "architecture_id": item.architecture_id,
                    "scenario_id": item.scenario_id,
                    "variant": variant,
                    "repetition": repetition,
                    "seed": seed,
                    "configuration": config,
                }
                runs.append(
                    {
                        **identity,
                        "experiment_id": hashlib.sha256(
                            _canonical(identity).encode("utf-8")
                        ).hexdigest(),
                        "campaign_phase": "confirmatory",
                        "control": variant == "control"
                        or configuration["fault_mode"] == "none",
                        "roles": roles,
                    }
                )
    rng.shuffle(runs)
    return {
        "campaign_phase": "confirmatory",
        "ranking_metric": metric,
        "higher_is_better": higher_is_better,
        "plan_seed": plan_seed,
        "repetitions": repetitions,
        "selected_scenarios": selected,
        "runs": runs,
    }


def repetition_decision(
    values: Sequence[float],
    seeds: Sequence[int],
    *,
    epsilon: float,
    min_repetitions: int,
    max_repetitions: int,
) -> dict[str, object]:
    """Heuristic 95% t-interval precision check, not a sequential-valid CI."""
    epsilon = _finite(epsilon, "epsilon")
    if epsilon <= 0:
        raise ValueError("epsilon must be positive and finite")
    if (
        isinstance(min_repetitions, bool)
        or isinstance(max_repetitions, bool)
        or not isinstance(min_repetitions, int)
        or not isinstance(max_repetitions, int)
        or not 2 <= min_repetitions <= max_repetitions
    ):
        raise ValueError("Repetition limits must satisfy 2 <= minimum <= maximum")
    if len(values) != len(seeds) or len(values) > max_repetitions:
        raise ValueError("Each observation requires a seed and must fit the limit")
    checked_seeds = [_seed(seed) for seed in seeds]
    if len(set(checked_seeds)) != len(checked_seeds):
        raise ValueError("Each repetition must use a distinct seed")
    sample = [_finite(value, "observation") for value in values]
    interval = None
    ratio = None
    variation_observed = None
    if len(sample) >= min_repetitions:
        interval = student_mean_interval(sample)
        mean = statistics.mean(sample)
        ci = interval["ci95"]
        if not isinstance(ci, list) or len(ci) != 2:
            raise TypeError("Student interval returned invalid confidence bounds")
        variation_observed = statistics.stdev(sample) > 0
        if mean != 0 and variation_observed:
            lower = _finite(ci[0], "lower confidence bound")
            upper = _finite(ci[1], "upper confidence bound")
            ratio = _finite((upper - lower) / abs(mean), "relative confidence width")
    converged = ratio is not None and ratio <= epsilon
    status = (
        "CONVERGED"
        if converged
        else "MAX_REPETITIONS"
        if len(sample) == max_repetitions
        else "NEEDS_MORE"
    )
    return {
        "status": status,
        "repetitions": len(sample),
        "additional_repetitions": 1 if status == "NEEDS_MORE" else 0,
        "interval": interval,
        "relative_ci_width": ratio,
        "variation_observed": variation_observed,
        "epsilon": epsilon,
        "limitation": (
            "Repeated precision checks are a stopping heuristic; ordinary t intervals "
            "do not guarantee 95% coverage under optional stopping. Zero means or "
            "zero observed variance do not establish convergence."
        ),
    }


def compare_paired(
    comparison_id: str,
    exploratory: Sequence[Observation],
    confirmatory: Sequence[Observation],
    *,
    metric: str,
    pairing_basis: str,
    historical_seeds: set[int],
) -> PairedComparison:
    """Paired t test on prespecified matched blocks with disjoint phase seeds."""
    if (
        not isinstance(comparison_id, str)
        or not comparison_id
        or not isinstance(metric, str)
        or not metric.strip()
        or not isinstance(pairing_basis, str)
        or not pairing_basis.strip()
    ):
        raise ValueError(
            "Comparison ID, metric and explicit pairing basis are required"
        )

    def index(rows: Sequence[Observation], phase: str) -> dict[str, Observation]:
        output = {}
        seeds = set()
        for row in rows:
            if (
                row.campaign_phase != phase
                or not isinstance(row.pair_id, str)
                or not row.pair_id
                or row.pair_id in output
            ):
                raise ValueError("Invalid phase or duplicate/missing pair ID")
            seed = _seed(row.seed_id)
            if seed in seeds:
                raise ValueError("Seeds must be unique within each phase")
            seeds.add(seed)
            _finite(row.value, "observation")
            if not isinstance(row.conditions, Mapping) or not row.conditions:
                raise ValueError("Matched conditions must be explicitly provided")
            for name in ("architecture_id", "scenario_id"):
                value = row.conditions.get(name)
                if not isinstance(value, str) or not value:
                    raise ValueError(f"Matched conditions require {name}")
            _canonical(dict(row.conditions))
            output[row.pair_id] = row
        return output

    old = index(exploratory, "exploratory")
    new = index(confirmatory, "confirmatory")
    if len(old) < 3 or old.keys() != new.keys():
        raise ValueError("At least three matching paired blocks are required")
    known_historical = {_seed(seed) for seed in historical_seeds}
    if not {row.seed_id for row in old.values()} <= known_historical:
        raise ValueError(
            "The complete historical seed set must include the paired blocks"
        )
    if known_historical & {row.seed_id for row in new.values()}:
        raise ValueError("Confirmatory seeds must be independent of historical seeds")
    keys = sorted(old)
    if any(
        _canonical(dict(old[key].conditions)) != _canonical(dict(new[key].conditions))
        for key in keys
    ):
        raise ValueError("Paired blocks must have identical controlled conditions")
    architectures = {old[key].conditions["architecture_id"] for key in keys}
    if len(architectures) != 1:
        raise ValueError("A comparison must refer to one architecture")
    before = [float(old[key].value) for key in keys]
    after = [float(new[key].value) for key in keys]
    differences = [
        _finite(b - a, "paired difference") for a, b in zip(before, after, strict=True)
    ]
    sd = statistics.stdev(differences)
    if sd == 0:
        raise ValueError("Paired test requires nonzero variance of differences")
    test = stats.ttest_rel(after, before)
    if not math.isfinite(float(test.pvalue)) or not math.isfinite(
        float(test.statistic)
    ):
        raise ValueError("Paired test returned a non-finite p-value")
    effect = _finite(statistics.mean(differences) / sd, "effect size")
    return PairedComparison(
        comparison_id=comparison_id,
        metric=metric,
        architecture_id=str(next(iter(architectures))),
        pairs=len(keys),
        mean_difference=statistics.mean(differences),
        cohens_dz=effect,
        p_value=float(test.pvalue),
        pairing_basis=pairing_basis,
    )


def promotion_decisions(
    comparisons: Sequence[PairedComparison],
    *,
    minimum_effect: float,
    higher_is_better: bool,
    fixed_horizon_confirmed: bool,
    correction: str = "holm",
) -> list[dict[str, object]]:
    """Gate the full family using fixed-horizon evidence and a favorable effect.

    Ordinary paired t-test p-values are not sequentially valid. After adaptive
    stopping use a separate fixed-horizon holdout for promotion.
    """
    threshold = _finite(minimum_effect, "minimum_effect")
    if (
        threshold <= 0
        or not isinstance(higher_is_better, bool)
        or not isinstance(fixed_horizon_confirmed, bool)
    ):
        raise ValueError(
            "A positive effect, direction and fixed-horizon status are required"
        )
    ids = [comparison.comparison_id for comparison in comparisons]
    if (
        not ids
        or any(not isinstance(item, str) or not item for item in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("A nonempty family with distinct comparison IDs is required")
    for comparison in comparisons:
        effect = _finite(comparison.cohens_dz, "effect size")
        difference = _finite(comparison.mean_difference, "mean difference")
        if (effect == 0) != (difference == 0) or (effect > 0) != (difference > 0):
            raise ValueError("Effect size and mean difference have inconsistent signs")
        if (
            isinstance(comparison.pairs, bool)
            or not isinstance(comparison.pairs, int)
            or comparison.pairs < 3
            or not isinstance(comparison.metric, str)
            or not comparison.metric.strip()
            or not isinstance(comparison.architecture_id, str)
            or not comparison.architecture_id
            or not isinstance(comparison.pairing_basis, str)
            or not comparison.pairing_basis.strip()
        ):
            raise ValueError("Every comparison requires matched evidence")
    if len({comparison.metric for comparison in comparisons}) != 1:
        raise ValueError("All comparisons in a family must use the same metric")
    adjusted = adjust_p_values(
        [item.p_value for item in comparisons], method=correction
    )
    return [
        {
            "comparison_id": item.comparison_id,
            "architecture_id": item.architecture_id,
            "metric": item.metric,
            "p_adjusted": p_value,
            "correction": correction,
            "cohens_dz": item.cohens_dz,
            "mean_difference": item.mean_difference,
            "minimum_effect": threshold,
            "p_value": item.p_value,
            "pairs": item.pairs,
            "pairing_basis": item.pairing_basis,
            "family_size": len(comparisons),
            "fixed_horizon_confirmed": fixed_horizon_confirmed,
            "assumptions": (
                "prespecified independent matched blocks and approximately normal "
                "paired differences; family must include all planned comparisons"
            ),
            "promotable": fixed_horizon_confirmed
            and p_value < 0.05
            and (item.cohens_dz if higher_is_better else -item.cohens_dz) >= threshold,
        }
        for item, p_value in zip(comparisons, adjusted, strict=True)
    ]
