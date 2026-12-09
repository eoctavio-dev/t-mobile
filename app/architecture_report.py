"""Generate an evidence-based report from locally available campaign snapshots."""

import json
import math
import os
import re
from pathlib import Path


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _scale_findings(path: Path) -> list[str]:
    groups: dict[tuple[str, str], list[dict[str, object]]] = {}
    with path.open(encoding="utf-8") as file:
        for line in file:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise TypeError(f"Invalid real-scale record in {path}")
            logging = row.get("logging_strategy")
            otel = row.get("otel_strategy")
            if not isinstance(logging, str) or not isinstance(otel, str):
                raise TypeError(f"Missing real-scale strategy in {path}")
            groups.setdefault((logging, otel), []).append(row)
    lines = [
        "",
        "## Real-scale HTTP observations",
        "",
        f"Source: {_cell(path.name)}; trace correlation is based on returned IDs, not Cloud Trace ingestion.",
        "",
        "| Logging | OTel | Requests | Accepted | Correlated / observed | HTTP P95 ms |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for (logging, otel), rows in sorted(groups.items()):
        latencies = sorted(
            float(row["http_latency_ms"])
            for row in rows
            if isinstance(row.get("http_latency_ms"), (float, int))
            and not isinstance(row.get("http_latency_ms"), bool)
        )
        p95 = (
            round(latencies[math.ceil(0.95 * len(latencies)) - 1], 2)
            if latencies
            else "N/A"
        )
        observed = sum(isinstance(row.get("correlated"), bool) for row in rows)
        correlated = sum(row.get("correlated") is True for row in rows)
        lines.append(
            f"| {_cell(logging)} | {_cell(otel)} | {len(rows)} | "
            f"{sum(row.get('accepted') is True for row in rows)} | "
            f"{correlated}/{observed} | {p95} |"
        )
    return lines


def _findings(windows: list[dict[str, object]]) -> list[str]:
    lines = ["", "## Trend Analysis & Soak Campaign Findings", ""]
    if not windows:
        return lines + ["No campaign windows available."]

    for window in windows:
        for field in ("requests", "blocked"):
            value = window[field]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"Invalid campaign {field}")
        if int(window["blocked"]) > int(window["requests"]):
            raise ValueError("Blocked count exceeds requests")
        for field in ("p95_ms", "correlation_rate_pct"):
            value = window[field]
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
                or (field == "correlation_rate_pct" and value > 100)
            ):
                raise ValueError(f"Invalid campaign {field}")

    p95 = [
        (window["window_index"], window["p95_ms"])
        for window in windows
        if window["p95_ms"] is not None
    ]
    if p95:
        peak_index, peak_value = max(p95, key=lambda item: item[1])
        lines.append(
            f"- Peak P95: {_cell(peak_value)} ms (window {_cell(peak_index)})."
        )
    else:
        lines.append("- Peak P95: unavailable (no successful requests measured).")

    requests = sum(int(window["requests"]) for window in windows)
    blocked = sum(int(window["blocked"]) for window in windows)
    if requests:
        lines.append(
            f"- Model Armor blocked {blocked}/{requests} requests "
            f"({100 * blocked / requests:.2f}% of all requests, not attack detection rate)."
        )
    else:
        lines.append("- Model Armor blocking rate: unavailable (no requests).")

    rates = [
        (window["window_index"], float(window["correlation_rate_pct"]))
        for window in windows
        if window["correlation_rate_pct"] is not None
    ]
    if rates:
        baseline = rates[0][1]
        minimum_position = min(range(len(rates)), key=lambda index: rates[index][1])
        minimum_index, minimum = rates[minimum_position]
        lines.append(
            f"- W3C correlation (HTTP 200 only): baseline {baseline:.2f}%; "
            f"minimum {minimum:.2f}% at window {_cell(minimum_index)}."
        )
        drop = next(
            (
                index
                for index in range(1, len(rates))
                if rates[index][1] < rates[index - 1][1]
            ),
            None,
        )
        if drop is not None:
            previous_index, previous_rate = rates[drop - 1]
            trough = min(range(drop, len(rates)), key=lambda index: rates[index][1])
            trough_index, trough_rate = rates[trough]
            lines.append(
                f"- Correlation dropped from {previous_rate:.2f}% at window "
                f"{_cell(previous_index)} to {trough_rate:.2f}% at window {_cell(trough_index)}."
            )
            later = rates[trough + 1 :]
            recovered = next((item for item in later if item[1] > trough_rate), None)
            if recovered:
                lines.append(
                    f"- After the drop, correlation rose to {recovered[1]:.2f}% "
                    f"at window {_cell(recovered[0])}; pre-drop level restoration "
                    + (
                        "observed."
                        if any(rate >= previous_rate for _, rate in later)
                        else "not observed."
                    )
                )
            else:
                lines.append("- No correlation recovery observed after the minimum.")
        else:
            lines.append("- No correlation drop between measured windows observed.")
    else:
        lines.append(
            "- W3C correlation: unavailable (no successful requests measured)."
        )

    flushes = [window.get("flush") for window in windows]
    known = [flush for flush in flushes if isinstance(flush, dict)]
    if known:
        lines += [
            (
                "- BigQuery flush results by window (reported rows include events; "
                "they do not prove rows were inserted):"
            ),
            "",
            "  | Window | bigquery_flush_status | Rows processed | Rows buffered | Events dropped |",
            "  | ---: | --- | ---: | ---: | --- |",
        ]
        for window, flush in zip(windows, flushes, strict=True):
            entry = flush if isinstance(flush, dict) else {}
            lines.append(
                "  | "
                + " | ".join(
                    _cell(value)
                    for value in (
                        window["window_index"],
                        entry.get("status", "unknown"),
                        entry.get("rows_processed", "unknown"),
                        entry.get("rows_buffered", "unknown"),
                        entry.get("events_dropped", "unknown"),
                    )
                )
                + " |"
            )
    else:
        lines.append(
            "- BigQuery flush status and rows processed: unavailable in this campaign file."
        )
    return lines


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
    campaigns = list(directory.glob("soak_*.json"))
    runner_campaigns = [path for path in campaigns if "_server_" not in path.name]
    campaigns = sorted(
        runner_campaigns or campaigns, key=lambda path: path.stat().st_mtime_ns
    )
    lines = [
        "# Architecture benchmark report",
        "",
        "Results reflect only files available to this process. Missing stages are not inferred.",
        "Legacy benchmark requests and tool behavior are simulated; they do not establish production capacity or security guarantees.",
        "The separate real-scale runner measures HTTP traffic and observed trace IDs between agent and MCP processes; Cloud Trace and BigQuery ingestion require independent verification.",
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
    scale_runs = sorted(directory.glob("real_scale_*.jsonl"))
    if scale_runs:
        lines += _scale_findings(scale_runs[-1])
    lines += ["", "## Latest soak campaign", ""]
    if campaigns:
        campaign = json.loads(campaigns[-1].read_text(encoding="utf-8"))
        windows = campaign["windows"]
        lines += [
            f"Profile: {_cell(campaign['profile'])}; started: {_cell(campaign['started_at'])}.",
            "",
            "| Window | Requests | P95 ms | Correlation % | Blocked | 429 | 507 |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for window in windows:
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
        windows = []
        lines.append("No soak campaign available.")
    lines += _findings(windows)
    lines += [
        "",
        "## Production Readiness Checklist (Sandbox vs. Enterprise GCP)",
        "",
        (
            "No live validation in `t-mobile-geap-sbox` is established by this report. "
            "Check deployment-specific evidence before marking any item complete."
        ),
        "",
        "| Capability | Sandbox / lab evidence | Enterprise GCP next steps |",
        "| --- | --- | --- |",
        "| Sidecar W3C | Separate local HTTP agent/MCP processes tested; Cloud Run sidecar not verified here. | Validate end-to-end propagation, service identity and isolation in the deployed environment. |",
        "| Hybrid Log Views | Lab strategy and logical views tested locally; no proof of live IAM isolation. | Configure and verify real log access controls, retention and monitoring. |",
        "| Model Armor Guardrails | Deterministic local simulation; not managed Google Cloud Model Armor or a mandatory perimeter. | Evaluate managed Model Armor, enforced routing, policies and access controls. |",
        "| DLP redaction | Pattern-based lab masking tested locally; not a comprehensive managed DLP guarantee. | Evaluate managed Sensitive Data Protection and validate policies against real data classifications. |",
        "| BigQuery fallback | Local file fallback and mocked insert tests; live sandbox streaming/fallback not verified here. | Grant least-privilege IAM, validate direct streaming, deduplication and durable replay. |",
        "| Cloud Trace / Monitoring | Direct exporters are disabled in the sandbox configuration. | Enable and validate native Cloud Trace gRPC and custom Monitoring descriptors with required permissions. |",
        "| VPC Service Controls | Not configured or validated by this lab. | Design and test service perimeters and supported integrations before enforcement. |",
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
