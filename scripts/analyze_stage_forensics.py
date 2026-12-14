#!/usr/bin/env python3
"""Analyze scale-runner stage latency, trace continuity and Pareto trade-offs."""

import argparse
import gzip
import json
import math
import random
from pathlib import Path
from typing import Any

STAGES = (
    "gateway_armor_ms",
    "agent_orch_ms",
    "mcp_tool_ms",
    "otel_collector_ms",
)
PHASES = ("1_PRE_FAULT", "2_FAULT_INJECTION", "3_RECOVERY")


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return round(ordered[index], 6)


def read_rows(paths: list[Path]) -> list[dict[str, Any]]:
    rows = []
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as file:
            for line_number, line in enumerate(file, 1):
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise TypeError(f"{path}:{line_number}: expected JSON object")
                rows.append(row)
    if not rows:
        raise ValueError("No campaign rows found")
    return rows


def _finite_values(rows: list[dict[str, Any]], key: str) -> list[float]:
    return [
        float(value)
        for row in rows
        if isinstance((value := row.get(key)), (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ]


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _variance(values: list[float]) -> float | None:
    if len(values) < 2:
        return None
    average = sum(values) / len(values)
    return sum((value - average) ** 2 for value in values) / (len(values) - 1)


def _covariance(left: list[float], right: list[float]) -> float | None:
    if len(left) != len(right) or len(left) < 2:
        return None
    left_mean = sum(left) / len(left)
    right_mean = sum(right) / len(right)
    return sum(
        (a - left_mean) * (b - right_mean) for a, b in zip(left, right, strict=True)
    ) / (len(left) - 1)


def _stage_statistics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for stage in STAGES:
        values = _finite_values(rows, stage)
        average = _mean(values)
        variance = _variance(values)
        stddev = math.sqrt(variance) if variance is not None else None
        skew = None
        if stddev:
            skew = (
                sum((value - average) ** 3 for value in values)
                / len(values)
                / (stddev**3)
            )
        result[stage] = {
            "count": len(values),
            "mean": round(average, 6) if average is not None else None,
            "stddev": round(stddev, 6) if stddev is not None else None,
            "skewness": round(skew, 6) if skew is not None else None,
            "p50": percentile(values, 0.50),
            "p95": percentile(values, 0.95),
            "p99": percentile(values, 0.99),
        }
    return result


def _variance_decomposition(rows: list[dict[str, Any]]) -> dict[str, Any]:
    complete = [
        [row.get(stage) for stage in STAGES]
        for row in rows
        if all(
            isinstance(row.get(stage), (int, float))
            and not isinstance(row.get(stage), bool)
            and math.isfinite(row[stage])
            for stage in STAGES
        )
    ]
    columns = [
        [float(sample[index]) for sample in complete] for index in range(len(STAGES))
    ]
    totals = [sum(sample) for sample in complete]
    total_variance = _variance(totals)
    covariance = {
        left: {
            right: (
                round(_covariance(columns[i], columns[j]), 6)
                if _covariance(columns[i], columns[j]) is not None
                else None
            )
            for j, right in enumerate(STAGES)
        }
        for i, left in enumerate(STAGES)
    }
    contributions = {}
    for index, stage in enumerate(STAGES):
        value = _covariance(columns[index], totals) if totals else None
        contributions[stage] = (
            round(value / total_variance * 100, 6)
            if value is not None and total_variance
            else None
        )
    return {
        "complete_rows": len(complete),
        "total_latency_variance": (
            round(total_variance, 6) if total_variance is not None else None
        ),
        "stage_variance_contribution_pct": contributions,
        "covariance_ms2": covariance,
        "mcp_collector_covariance_ms2": covariance[STAGES[2]][STAGES[3]],
    }


def _trace_and_saturation(rows: list[dict[str, Any]]) -> dict[str, Any]:
    drop_rhos = [
        float(row["utilization_rho"])
        for row in rows
        if row.get("otel_dropped_spans", 0) > 0
        and isinstance(row.get("utilization_rho"), (int, float))
        and not isinstance(row.get("utilization_rho"), bool)
        and math.isfinite(row["utilization_rho"])
    ]
    phases = {}
    for phase in PHASES:
        selected = [row for row in rows if row.get("fault_phase") == phase]
        valid = [
            row
            for row in selected
            if all(
                isinstance(row.get(key), str)
                for key in ("client_trace_id", "agent_trace_id", "mcp_trace_id")
            )
        ]
        continuous = sum(
            row["client_trace_id"] == row["agent_trace_id"] == row["mcp_trace_id"]
            for row in valid
        )
        phases[phase] = {
            "requests": len(selected),
            "trace_observations": len(valid),
            "continuity_rate": continuous / len(valid) if valid else None,
        }
    return {
        "first_drop_utilization_rho": min(drop_rhos) if drop_rhos else None,
        "trace_continuity_by_fault_phase": phases,
    }


def _pareto(
    rows: list[dict[str, Any]], total_execution_duration_s: float | None = None
) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        architecture = (row.get("logging_strategy"), row.get("otel_strategy"))
        if all(isinstance(part, str) for part in architecture):
            grouped.setdefault(architecture, []).append(row)
    candidates = []
    for (logging, otel), entries in sorted(grouped.items()):
        latencies = _finite_values(entries, "latency_ms")
        costs = _finite_values(entries, "total_cost_usd_1m")
        goodput = _finite_values(entries, "auditable_goodput_rps")
        if total_execution_duration_s and total_execution_duration_s > 0:
            audited = sum(
                row.get("trace_continuity_status") == "FULL_END_TO_END"
                for row in entries
            )
            goodput = [audited / total_execution_duration_s]
        if not latencies or not costs or not goodput:
            continue
        candidates.append(
            {
                "logging_strategy": logging,
                "otel_strategy": otel,
                "p95_latency_ms": percentile(latencies, 0.95),
                "total_cost_usd_1m": _mean(costs),
                "auditable_goodput_rps": _mean(goodput),
            }
        )
    frontier = []
    for candidate in candidates:
        dominated = any(
            other is not candidate
            and other["p95_latency_ms"] <= candidate["p95_latency_ms"]
            and other["total_cost_usd_1m"] <= candidate["total_cost_usd_1m"]
            and other["auditable_goodput_rps"] >= candidate["auditable_goodput_rps"]
            and (
                other["p95_latency_ms"] < candidate["p95_latency_ms"]
                or other["total_cost_usd_1m"] < candidate["total_cost_usd_1m"]
                or other["auditable_goodput_rps"] > candidate["auditable_goodput_rps"]
            )
            for other in candidates
        )
        if not dominated:
            goodput = candidate["auditable_goodput_rps"]
            candidate["cost_per_auditable_rps"] = (
                candidate["total_cost_usd_1m"] / goodput if goodput else None
            )
            frontier.append(candidate)
    return frontier


def _kde_overlap(left: list[float], right: list[float]) -> float | None:
    if len(left) < 2 or len(right) < 2:
        return None
    low, high = min(left + right), max(left + right)
    if low == high:
        return 100.0
    bandwidth = max((high - low) / 100, 1e-9)
    grid = [low + (high - low) * index / 200 for index in range(201)]

    def density(values: list[float], x: float) -> float:
        return sum(
            math.exp(-0.5 * ((x - value) / bandwidth) ** 2) for value in values
        ) / (len(values) * bandwidth * math.sqrt(2 * math.pi))

    a = [density(left, point) for point in grid]
    b = [density(right, point) for point in grid]
    area_a = sum(a)
    area_b = sum(b)
    overlap = sum(min(x / area_a, y / area_b) for x, y in zip(a, b, strict=True))
    return round(overlap * 100, 4)


def _covariance_vector(rows: list[dict[str, Any]]) -> list[float] | None:
    complete = [
        row
        for row in rows
        if all(
            isinstance(row.get(stage), (int, float))
            and not isinstance(row.get(stage), bool)
            and math.isfinite(row[stage])
            for stage in STAGES
        )
    ]
    if len(complete) < 2:
        return None
    columns = [[float(row[stage]) for row in complete] for stage in STAGES]
    return [
        _covariance(columns[i], columns[j]) or 0.0
        for i in range(len(STAGES))
        for j in range(i, len(STAGES))
    ]


def _fidelity(
    rows: list[dict[str, Any]], reference: list[dict[str, Any]]
) -> dict[str, Any]:
    local_values = _finite_values(rows, "latency_ms")
    reference_values = _finite_values(reference, "latency_ms")
    overlap = _kde_overlap(local_values, reference_values)
    current_covariance = _covariance_vector(rows)
    reference_covariance = _covariance_vector(reference)
    cosine = None
    if current_covariance is not None and reference_covariance is not None:
        norm_a = math.sqrt(sum(value**2 for value in current_covariance))
        norm_b = math.sqrt(sum(value**2 for value in reference_covariance))
        if norm_a and norm_b:
            cosine = sum(
                a * b
                for a, b in zip(current_covariance, reference_covariance, strict=True)
            ) / (norm_a * norm_b)
    rng = random.Random(1729)
    intervals = {}
    for q in (0.50, 0.95, 0.99):
        samples = []
        if len(local_values) >= 2:
            for _ in range(300):
                bootstrap = [
                    local_values[rng.randrange(len(local_values))] for _ in local_values
                ]
                value = percentile(bootstrap, q)
                if value is not None:
                    samples.append(value)
        intervals[str(int(q * 100))] = {
            "estimate_ms": percentile(local_values, q),
            "ci95_ms": [percentile(samples, 0.025), percentile(samples, 0.975)]
            if samples
            else None,
        }
    similarities = {
        key: (
            min(overlap, cosine * 100)
            if overlap is not None and cosine is not None
            else None
        )
        for key in ("50", "95", "99")
    }
    max_similar_percentile = max(
        (
            int(key)
            for key, value in similarities.items()
            if value is not None and value >= 85
        ),
        default=None,
    )
    return {
        "kde_overlap_pct": overlap,
        "covariance_frobenius_cosine_pct": (
            round(cosine * 100, 4) if cosine is not None else None
        ),
        "bootstrap_latency_percentiles": intervals,
        "combined_similarity_pct_by_percentile": similarities,
        "highest_percentile_at_similarity_85_pct": max_similar_percentile,
    }


def analyze(
    paths: list[Path],
    reference_path: Path | None = None,
    total_execution_duration_s: float | None = None,
) -> dict[str, Any]:
    rows = read_rows(paths)
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(
            str(row.get(field, "unknown"))
            for field in (
                "logging_strategy",
                "otel_strategy",
                "traffic_shape",
                "fault_phase",
            )
        )
        grouped.setdefault(key, []).append(row)
    groups = []
    for key, entries in sorted(grouped.items()):
        groups.append(
            {
                "logging_strategy": key[0],
                "otel_strategy": key[1],
                "traffic_shape": key[2],
                "fault_phase": key[3],
                "requests": len(entries),
                "stage_latency": _stage_statistics(entries),
                "variance_decomposition": _variance_decomposition(entries),
            }
        )
    report: dict[str, Any] = {
        "source_files": [str(path) for path in paths],
        "rows": len(rows),
        "groups": groups,
        "saturation_and_trace_continuity": _trace_and_saturation(rows),
        "total_execution_duration_s": total_execution_duration_s,
        "pareto_frontier": _pareto(rows, total_execution_duration_s),
    }
    if reference_path is not None:
        report["digital_twin_fidelity"] = _fidelity(rows, read_rows([reference_path]))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--reference-file", type=Path)
    parser.add_argument("--total-execution-duration-s", type=float)
    parser.add_argument(
        "--json-out", type=Path, default=Path("reports/forensics_stage_analysis.json")
    )
    parser.add_argument("--csv-out", type=Path)
    args = parser.parse_args(argv)
    report = analyze(args.inputs, args.reference_file, args.total_execution_duration_s)
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.csv_out:
        import csv

        args.csv_out.parent.mkdir(parents=True, exist_ok=True)
        with args.csv_out.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(
                file,
                fieldnames=(
                    "logging_strategy",
                    "otel_strategy",
                    "traffic_shape",
                    "fault_phase",
                    "requests",
                    "stage_latency",
                ),
            )
            writer.writeheader()
            for row in report["groups"]:
                writer.writerow(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
