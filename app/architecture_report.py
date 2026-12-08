"""Generate an evidence-based report from locally available campaign snapshots."""

import json
import os
import re
from pathlib import Path


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def generate(directory: Path | None = None) -> str:
    directory = directory or Path(os.getenv("DATASET_DIR", "/tmp/datasets"))
    table = os.getenv(
        "BIGQUERY_TABLE", "t-mobile-geap-sbox.telemetry_lab.simulation_traces"
    )
    if not re.fullmatch(
        r"[a-z0-9][a-z0-9-]{0,62}\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+", table
    ):
        raise ValueError("Invalid BIGQUERY_TABLE")
    snapshots = sorted((directory / "runs").glob("*.json"))
    campaigns = sorted(
        directory.glob("soak_*.json"), key=lambda path: path.stat().st_mtime_ns
    )
    lines = [
        "# Architecture benchmark report",
        "",
        "Results reflect only files available to this process. Missing stages are not inferred.",
        "Metrics are synthetic lab measurements, not production capacity or security guarantees.",
        "",
        "## Stage snapshots",
        "",
        "| Stage | Timestamp | Top combination | E2E correlation % | P95 ms |",
        "| --- | --- | --- | ---: | ---: |",
    ]
    for path in snapshots:
        data = json.loads(path.read_text(encoding="utf-8"))
        matrix = data["steps"]["matrix"]
        lines.append(
            "| "
            + " | ".join(
                _cell(value)
                for value in (
                    data["stage"],
                    data["timestamp"],
                    matrix["top_combo"],
                    matrix["e2e_corr_pct"],
                    matrix["p95_ms"],
                )
            )
            + " |"
        )
    if not snapshots:
        lines.append("| No snapshots available | — | — | — | — |")
    lines += ["", "## Latest soak campaign", ""]
    if campaigns:
        campaign = json.loads(campaigns[-1].read_text(encoding="utf-8"))
        lines += [
            f"Profile: {_cell(campaign['profile'])}; started: {_cell(campaign['started_at'])}.",
            "",
            "| Window | Requests | P95 ms | Correlation % | Blocked | 429 | 507 |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for window in campaign["windows"]:
            lines.append(
                "| "
                + " | ".join(
                    _cell(window[key])
                    for key in (
                        "window_index",
                        "requests",
                        "p95_ms",
                        "correlation_rate_pct",
                        "blocked",
                        "errors_429",
                        "errors_507",
                    )
                )
                + " |"
            )
    else:
        lines.append("No soak campaign available.")
    lines += [
        "",
        "## BigQuery",
        "",
        "```sql",
        f"SELECT recorded_at, profile, window_index, p95_ms, correlation_rate_pct, blocked, errors_429, errors_507 FROM `{table}` WHERE event_type = 'soak_window' ORDER BY recorded_at DESC;",
        "```",
        "",
        "## Cloud Log Analytics",
        "",
        "Replace `PROJECT_ID` with the project containing the `_Default` log bucket.",
        "",
        "```sql",
        "SELECT timestamp, JSON_VALUE(json_payload.team_id) AS team, JSON_VALUE(json_payload.verdict) AS verdict FROM `PROJECT_ID.global._Default._AllLogs` WHERE JSON_VALUE(json_payload.event_type) = 'model_armor_decision' ORDER BY timestamp DESC LIMIT 100;",
        "```",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    path = Path("docs/ARCHITECTURE_BENCHMARK_REPORT.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(generate(), encoding="utf-8")
    print(f"Saved {path}")


if __name__ == "__main__":
    main()
