"""Critical-path analysis from explicitly supplied deployment timings."""

import argparse
import hashlib
import heapq
import json
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from v16.telemetry.reconciler import read_jsonl

STAGES = (
    "gitlab_ci",
    "cloud_build",
    "terraform_init",
    "terraform_plan",
    "terraform_apply",
    "infra_provisioning",
    "container_build",
    "image_upload",
    "cloud_run_deploy",
    "service_readiness",
    "health_checks",
    "gateway_registration",
    "e2e_validation",
)


@dataclass(frozen=True)
class StageTiming:
    stage: str
    started_at: datetime
    finished_at: datetime
    source_ref: str

    @property
    def microseconds(self) -> int:
        return (self.finished_at - self.started_at) // timedelta(microseconds=1)


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _time(value: object, name: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a timestamp with timezone")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{name} must be a valid ISO 8601 timestamp") from error
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return result.astimezone(UTC)


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _dependencies(raw: object) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    if not isinstance(raw, dict) or set(raw) != set(STAGES):
        raise ValueError("Dependencies must define exactly the 13 required stages")
    parents: dict[str, tuple[str, ...]] = {}
    children: dict[str, list[str]] = {stage: [] for stage in STAGES}
    for stage in STAGES:
        values = raw[stage]
        if not isinstance(values, list) or any(
            not isinstance(value, str) or value not in STAGES for value in values
        ):
            raise ValueError(f"Invalid dependencies for {stage}")
        if stage in values or len(set(values)) != len(values):
            raise ValueError(f"Duplicate or self dependency for {stage}")
        parents[stage] = tuple(sorted(values))
        for parent in values:
            children[parent].append(stage)
    pending = {stage: len(parents[stage]) for stage in STAGES}
    ready = [stage for stage in STAGES if pending[stage] == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        stage = heapq.heappop(ready)
        order.append(stage)
        for child in children[stage]:
            pending[child] -= 1
            if pending[child] == 0:
                heapq.heappush(ready, child)
    if len(order) != len(STAGES):
        raise ValueError("Dependency graph contains a cycle")
    return parents, order


def _load_timing(
    path: Path,
) -> tuple[str, dict[str, StageTiming], dict[str, str], str]:
    before = _digest(path)
    rows = list(read_jsonl([path]))
    after = _digest(path)
    if before != after:
        raise ValueError("Timing artifact changed during analysis")
    timings: dict[str, StageTiming] = {}
    execution_id = None
    context = None
    for row in rows:
        current_id = _nonempty(row.get("execution_id"), "execution_id")
        if execution_id is None:
            execution_id = current_id
        elif execution_id != current_id:
            raise ValueError("A timing file must contain one execution_id")
        current_context = row.get("context")
        if not isinstance(current_context, dict) or any(
            not isinstance(key, str)
            or not isinstance(value, str)
            or not value.strip()
            or value.strip().casefold() in {"unknown", "unobserved"}
            for key, value in current_context.items()
        ):
            raise ValueError("Timing context must contain observed string values")
        if (
            not {"pipeline_id", "environment", "architecture_id"}
            <= current_context.keys()
        ):
            raise ValueError(
                "Timing context requires pipeline_id, environment and architecture_id"
            )
        if context is None:
            context = current_context
        elif context != current_context:
            raise ValueError("A timing file must use one deployment context")
        stage = _nonempty(row.get("stage"), "stage")
        if stage not in STAGES or stage in timings:
            raise ValueError(f"Unknown or duplicate stage: {stage}")
        start = _time(row.get("started_at"), "started_at")
        end = _time(row.get("finished_at"), "finished_at")
        if end < start:
            raise ValueError(f"{stage} finishes before it starts")
        timings[stage] = StageTiming(
            stage, start, end, _nonempty(row.get("source_ref"), "source_ref")
        )
    if execution_id is None or context is None or set(timings) != set(STAGES):
        missing = sorted(set(STAGES) - set(timings))
        raise ValueError(f"All 13 measured stages are required; missing: {missing}")
    return execution_id, timings, context, before


def _analyze(
    execution_id: str,
    timings: Mapping[str, StageTiming],
    parents: Mapping[str, tuple[str, ...]],
    order: Sequence[str],
) -> dict[str, Any]:
    for stage in order:
        for parent in parents[stage]:
            if timings[parent].finished_at > timings[stage].started_at:
                raise ValueError(
                    f"Observed timing violates dependency {parent} -> {stage}"
                )
    children: dict[str, list[str]] = {stage: [] for stage in STAGES}
    for stage in order:
        for parent in parents[stage]:
            children[parent].append(stage)
    earliest_start: dict[str, int] = {}
    earliest_finish: dict[str, int] = {}
    path_count: dict[str, int] = {}
    chosen_parent: dict[str, str | None] = {}
    for stage in order:
        start = max((earliest_finish[parent] for parent in parents[stage]), default=0)
        predecessors = [
            parent for parent in parents[stage] if earliest_finish[parent] == start
        ]
        earliest_start[stage] = start
        earliest_finish[stage] = start + timings[stage].microseconds
        path_count[stage] = (
            sum(path_count[parent] for parent in predecessors) if predecessors else 1
        )
        chosen_parent[stage] = min(predecessors) if predecessors else None
    terminals = [stage for stage in order if not children[stage]]
    critical_duration = max(earliest_finish[stage] for stage in terminals)
    critical_terminals = [
        stage for stage in terminals if earliest_finish[stage] == critical_duration
    ]
    latest_start: dict[str, int] = {}
    latest_finish: dict[str, int] = {}
    for stage in reversed(order):
        finish = min(
            (latest_start[child] for child in children[stage]),
            default=critical_duration,
        )
        latest_finish[stage] = finish
        latest_start[stage] = finish - timings[stage].microseconds
    one_path = []
    cursor: str | None = min(critical_terminals)
    while cursor is not None:
        one_path.append(cursor)
        cursor = chosen_parent[cursor]
    one_path.reverse()
    total = sum(timing.microseconds for timing in timings.values())
    observed_wall = (
        max(timing.finished_at for timing in timings.values())
        - min(timing.started_at for timing in timings.values())
    ).total_seconds()
    stages = [
        {
            "stage": stage,
            "duration_s": timings[stage].microseconds / 1_000_000,
            "earliest_start_s": earliest_start[stage] / 1_000_000,
            "earliest_finish_s": earliest_finish[stage] / 1_000_000,
            "latest_start_s": latest_start[stage] / 1_000_000,
            "latest_finish_s": latest_finish[stage] / 1_000_000,
            "slack_s": (latest_start[stage] - earliest_start[stage]) / 1_000_000,
            "source_ref": timings[stage].source_ref,
        }
        for stage in order
    ]
    return {
        "execution_id": execution_id,
        "critical_path": one_path,
        "critical_path_count": sum(path_count[stage] for stage in critical_terminals),
        "critical_path_duration_s": critical_duration / 1_000_000,
        "observed_wall_duration_s": observed_wall,
        "hypothetical_serial_duration_s": total / 1_000_000,
        "hypothetical_serial_to_ideal_reduction_s": (total - critical_duration)
        / 1_000_000,
        "hypothetical_serial_to_ideal_speedup": total / critical_duration
        if critical_duration
        else None,
        "stages": stages,
        "critical_stages_by_duration": sorted(
            (row["stage"] for row in stages if row["slack_s"] == 0),
            key=lambda stage: (-timings[stage].microseconds, stage),
        ),
        "limitation": (
            "CPM uses supplied dependencies and observed stage durations. Its "
            "hypothetical serial-to-ideal reduction is not a measured achievable "
            "speedup; attribution, synchronized clocks and dependency validity "
            "require external evidence."
        ),
    }


def analyze_deployments(
    timing_files: Sequence[Path], dependencies_path: Path, *, evidence_kind: str
) -> dict[str, Any]:
    """Analyze measured or explicitly synthetic JSONL timings without writes."""
    if evidence_kind not in {"measured", "synthetic_test"}:
        raise ValueError("evidence_kind must be measured or synthetic_test")
    if not timing_files:
        raise ValueError("At least one timing file is required")
    before = _digest(dependencies_path)
    raw = json.loads(dependencies_path.read_text(encoding="utf-8"))
    if _digest(dependencies_path) != before:
        raise ValueError("Dependency artifact changed during analysis")
    parents, order = _dependencies(raw)
    results = []
    seen: set[str] = set()
    context = None
    for path in timing_files:
        execution_id, timings, current_context, digest = _load_timing(path)
        if context is None:
            context = current_context
        elif context != current_context:
            raise ValueError("Historical deployments must use identical contexts")
        if execution_id in seen:
            raise ValueError("Duplicate execution_id")
        seen.add(execution_id)
        result = _analyze(execution_id, timings, parents, order)
        result["timing_artifact"] = {"path": str(path), "sha256": digest}
        results.append(result)
    history = []
    for stage in STAGES:
        values = [
            row["duration_s"]
            for result in results
            for row in result["stages"]
            if row["stage"] == stage
        ]
        history.append(
            {
                "stage": stage,
                "executions": len(values),
                "mean_duration_s": statistics.mean(values),
                "sample_stddev_s": statistics.stdev(values)
                if len(values) >= 2
                else None,
            }
        )
    return {
        "evidence_kind": evidence_kind,
        "evidence_notice": "Evidence kind and source references are caller declarations, not independently verified.",
        "dependency_artifact": {"path": str(dependencies_path), "sha256": before},
        "context": context,
        "executions": results,
        "historical_variability": history,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("timing_files", nargs="+", type=Path)
    parser.add_argument("--dependencies", required=True, type=Path)
    parser.add_argument(
        "--evidence-kind", choices=("measured", "synthetic_test"), required=True
    )
    args = parser.parse_args(argv)
    result = analyze_deployments(
        args.timing_files, args.dependencies, evidence_kind=args.evidence_kind
    )
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
