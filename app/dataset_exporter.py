"""Exporta los resultados del benchmark como CSV/JSONL tabulares."""

import csv
import json
import os
from pathlib import Path

REQUEST_COLUMNS = [
    "run_id",
    "combination_id",
    "logging_strategy",
    "otel_strategy",
    "agent_id",
    "team_id",
    "selected_tool",
    "http_status",
    "latency_ms",
    "mcp_had_spike",
    "trace_propagated",
    "structured_log_intact",
    "pii_leaked",
]
SUMMARY_COLUMNS = [
    "run_id",
    "combination_id",
    "logging_strategy",
    "otel_strategy",
    "requests",
    "success_rate_pct",
    "error_429_pct",
    "error_507_pct",
    "e2e_correlation_pct",
    "pii_leak_pct",
    "p50_ms",
    "p95_ms",
    "p99_ms",
]
SCALING_COLUMNS = [
    "agents",
    "concurrency",
    "combination_id",
    "logging_strategy",
    "otel_strategy",
    "requests",
    "success_rate_pct",
    "error_429_pct",
    "error_507_pct",
    "e2e_correlation_pct",
    "pii_leak_pct",
    "p50_ms",
    "p95_ms",
    "p99_ms",
]


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, object]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)


def _output_dir(path: Path | None) -> Path:
    return path if path is not None else Path(os.getenv("DATASET_DIR", "/tmp/datasets"))


def export_datasets(
    request_rows: list[dict[str, object]],
    summary_rows: list[dict[str, object]],
    output_dir: Path | None = None,
) -> dict[str, str]:
    output_dir = _output_dir(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "requests_csv": output_dir / "requests_dataset.csv",
        "requests_jsonl": output_dir / "requests_dataset.jsonl",
        "summary_csv": output_dir / "summary_dataset.csv",
    }
    _write_csv(paths["requests_csv"], REQUEST_COLUMNS, request_rows)
    _write_csv(paths["summary_csv"], SUMMARY_COLUMNS, summary_rows)
    with paths["requests_jsonl"].open("w", encoding="utf-8") as handle:
        for row in request_rows:
            handle.write(json.dumps(row) + "\n")
    return {name: str(path) for name, path in paths.items()}


def write_scaling(rows: list[dict[str, object]], output_dir: Path | None = None) -> str:
    output_dir = _output_dir(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "scaling_dataset.csv"
    _write_csv(path, SCALING_COLUMNS, rows)
    return str(path)
