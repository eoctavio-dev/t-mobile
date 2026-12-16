"""Compare observed metrics only when declared workload controls match."""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from v16.architectures.catalog import Architecture

CONTROL_FIELDS = (
    "agents_count",
    "concurrency",
    "target_rps",
    "traffic_shape",
    "fault_mode",
)


@dataclass(frozen=True)
class Experiment:
    """One observed run; unavailable metrics must be explicitly None."""

    run_id: str
    architecture: Architecture
    controls: Mapping[str, object]
    metrics: Mapping[str, float | None]


def validate_controls(values: Mapping[str, object]) -> dict[str, object]:
    """Validate the five observed workload controls used in comparisons."""
    result: dict[str, object] = {}
    for field in CONTROL_FIELDS:
        if field not in values:
            raise ValueError(f"Missing control: {field}")
        value = values[field]
        if field in {"agents_count", "concurrency"}:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{field} must be a positive integer")
        elif field == "target_rps":
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValueError("target_rps must be a positive finite number")
            value = float(value)
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        elif value.strip().casefold() in {"unknown", "unobserved"}:
            raise ValueError(f"{field} must be observed before comparison")
        result[field] = value
    return result


def compare_architectures(
    left: Sequence[Experiment],
    right: Sequence[Experiment],
    *,
    metrics: Sequence[str],
) -> dict[str, object]:
    """Summarize two architectures under identical declared workload controls.

    This descriptive comparison does not establish significance or causality.
    Seed, timing and deployment differences are not covered by these controls.
    """
    if not left or not right:
        raise ValueError("Both architectures require at least one experiment")
    if (
        not metrics
        or isinstance(metrics, str)
        or any(not isinstance(metric, str) or not metric.strip() for metric in metrics)
        or len(set(metrics)) != len(metrics)
    ):
        raise ValueError("Metrics must be a nonempty list of distinct names")
    architecture_left, architecture_right = left[0].architecture, right[0].architecture
    if not isinstance(architecture_left, Architecture) or not isinstance(
        architecture_right, Architecture
    ):
        raise TypeError("Each experiment requires a catalog architecture")
    if architecture_left == architecture_right:
        raise ValueError("Architectures must differ")
    reference = validate_controls(left[0].controls)
    samples: list[dict[str, list[float]]] = []
    missing: list[dict[str, int]] = []
    for experiments, architecture in (
        (left, architecture_left),
        (right, architecture_right),
    ):
        seen: set[str] = set()
        values = {metric: [] for metric in metrics}
        unavailable = dict.fromkeys(metrics, 0)
        for experiment in experiments:
            if (
                not isinstance(experiment.run_id, str)
                or not experiment.run_id.strip()
                or experiment.run_id in seen
            ):
                raise ValueError(
                    "Run IDs must be non-empty and unique per architecture"
                )
            seen.add(experiment.run_id)
            if experiment.architecture != architecture:
                raise ValueError("A comparison side must contain one architecture")
            actual = validate_controls(experiment.controls)
            differences = [
                field for field in CONTROL_FIELDS if actual[field] != reference[field]
            ]
            if differences:
                raise ValueError(
                    f"Controlled workload differs: {', '.join(differences)}"
                )
            for metric in metrics:
                if metric not in experiment.metrics:
                    raise ValueError(f"Missing metric field: {metric}")
                value = experiment.metrics[metric]
                if value is None:
                    unavailable[metric] += 1
                elif (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(value)
                ):
                    raise ValueError(f"{metric} must be finite or null")
                else:
                    values[metric].append(float(value))
        samples.append(values)
        missing.append(unavailable)
    comparisons: dict[str, object] = {}
    for metric in metrics:
        left_values, right_values = samples[0][metric], samples[1][metric]
        left_mean = statistics.mean(left_values) if left_values else None
        right_mean = statistics.mean(right_values) if right_values else None
        complete = missing[0][metric] == 0 and missing[1][metric] == 0
        delta = (
            right_mean - left_mean
            if complete and left_mean is not None and right_mean is not None
            else None
        )
        if delta is not None and not math.isfinite(delta):
            raise ValueError(f"{metric} mean difference is not finite")
        comparisons[metric] = {
            "status": "COMPARABLE" if complete else "MISSING_OBSERVATIONS",
            "left": {
                "observed": len(left_values),
                "missing": missing[0][metric],
                "mean": left_mean,
            },
            "right": {
                "observed": len(right_values),
                "missing": missing[1][metric],
                "mean": right_mean,
            },
            "right_minus_left": delta,
        }
    return {
        "left_architecture": architecture_left.architecture_id,
        "right_architecture": architecture_right.architecture_id,
        "left_run_ids": [experiment.run_id for experiment in left],
        "right_run_ids": [experiment.run_id for experiment in right],
        "controls": reference,
        "metrics": comparisons,
        "limitation": (
            "Only the five declared workload controls were checked; seed, timing, "
            "deployment and other confounders are not controlled. Descriptive "
            "differences do not establish significance or causality."
        ),
    }
