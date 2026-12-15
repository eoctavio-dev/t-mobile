"""Summarize one real-scale JSONL campaign without including request payloads."""

import argparse
import gzip
import json
import math
from pathlib import Path


def percentile(values: list[float], percentile_value: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return round(values[math.ceil(percentile_value * len(values)) - 1], 2)


def summarize(
    path: Path, total_execution_duration_s: float | None = None
) -> dict[str, object]:
    groups: dict[tuple[str, str], list[dict[str, object]]] = {}
    phases: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    rows = []
    with (
        gzip.open(path, "rt", encoding="utf-8")
        if path.suffix == ".gz"
        else path.open(encoding="utf-8")
    ) as file:
        for line in file:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise TypeError("Invalid campaign row")
            rows.append(row)
    if not rows:
        raise ValueError("Campaign has no rows")
    keys = (
        "idSeed",
        "seed",
        "agents_count",
        "concurrency",
        "target_rps",
        "traffic_shape",
    )
    metadata = {key: rows[0][key] for key in keys}
    if any(any(row[key] != metadata[key] for key in keys) for row in rows):
        raise ValueError("Campaign rows contain inconsistent metadata")
    for row in rows:
        logging, otel = row["logging_strategy"], row["otel_strategy"]
        if not isinstance(logging, str) or not isinstance(otel, str):
            raise TypeError("Invalid campaign strategy")
        groups.setdefault((logging, otel), []).append(row)
        phase = row.get("fault_phase")
        if isinstance(phase, str):
            phases.setdefault((logging, otel, phase), []).append(row)

    def metrics(entries: list[dict[str, object]]) -> dict[str, object]:
        latencies = [
            float(value)
            for entry in entries
            if isinstance((value := entry.get("http_latency_ms")), (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value >= 0
        ]
        observed = sum(isinstance(entry.get("correlated"), bool) for entry in entries)
        correlated = sum(entry.get("correlated") is True for entry in entries)
        result: dict[str, object] = {
            "requests": len(entries),
            "accepted": sum(entry.get("accepted") is True for entry in entries),
            "correlated": correlated,
            "correlation_observed": observed,
            "correlation_rate": correlated / observed if observed else None,
            "http_p50_ms": percentile(latencies, 0.50),
            "http_p95_ms": percentile(latencies, 0.95),
            "http_p99_ms": percentile(latencies, 0.99),
        }
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            values = [entry.get(key) for entry in entries]
            result[key] = (
                sum(value for value in values if isinstance(value, int))
                if all(
                    isinstance(value, int)
                    and not isinstance(value, bool)
                    and value >= 0
                    for value in values
                )
                else None
            )
        return result

    injected = [row for row in rows if row.get("injected_fault") not in (None, "NONE")]
    correlated = sum(
        row.get("trace_continuity_status") == "FULL_END_TO_END" for row in rows
    )
    auditable_goodput = (
        correlated / total_execution_duration_s
        if total_execution_duration_s and total_execution_duration_s > 0
        else None
    )
    costs = [
        float(value)
        for row in rows
        if isinstance((value := row.get("total_cost_usd_1m")), (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ]
    average_cost = sum(costs) / len(costs) if costs else None
    return {
        **metadata,
        **metrics(rows),
        "prompting_version": "v0.15.01",
        "total_requests": len(rows),
        "total_execution_duration_s": total_execution_duration_s,
        "auditable_goodput_rps": auditable_goodput,
        "fault_injection_summary": {
            "total_injected": len(injected),
            "mttd_s": None,
            "mttr_s": None,
        },
        "cost_summary": {
            "total_cost_usd_1m": average_cost,
            "cost_per_auditable_rps": (
                average_cost / auditable_goodput
                if average_cost is not None and auditable_goodput
                else None
            ),
        },
        "combinations": [
            {"logging_strategy": logging, "otel_strategy": otel, **metrics(entries)}
            for (logging, otel), entries in sorted(groups.items())
        ],
        "combinations_by_fault_phase": [
            {
                "logging_strategy": logging,
                "otel_strategy": otel,
                "fault_phase": phase,
                **metrics(entries),
            }
            for (logging, otel, phase), entries in sorted(phases.items())
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--total-execution-duration-s", type=float)
    args = parser.parse_args()
    result = summarize(args.input, args.total_execution_duration_s)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as file:
        json.dump(result, file, indent=2)
        file.write("\n")


if __name__ == "__main__":
    main()
