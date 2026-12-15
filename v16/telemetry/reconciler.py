"""Reconcile telemetry evidence without inferring unobserved delivery or loss."""

import argparse
import gzip
import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from statistics import mean
from typing import Any

STRATEGIES = {"centralized_sinks", "decentralized_sinks", "hybrid_log_views"}
TRACE = re.compile(r"[0-9a-f]{32}")
SPAN = re.compile(r"[0-9a-f]{16}")


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def read_jsonl(paths: Iterable[Path]) -> Iterator[dict[str, Any]]:
    """Read plain or gzip JSONL without modifying input files."""
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                try:
                    row = json.loads(line, parse_constant=_reject_constant)
                except (json.JSONDecodeError, ValueError) as error:
                    raise ValueError(f"{path}:{number}: invalid JSON") from error
                if not isinstance(row, dict):
                    raise TypeError(f"{path}:{number}: expected JSON object")
                yield row


def _timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be an ISO 8601 timestamp with timezone")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"Invalid {field} timestamp") from error
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return result.astimezone(UTC)


def _text(row: dict[str, Any], field: str) -> str:
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _number(value: object, field: str, *, minimum: float = 0) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
    ):
        raise ValueError(f"{field} must be a finite number >= {minimum}")
    return float(value)


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


@dataclass(frozen=True)
class Event:
    signal: str
    event_id: str
    trace_id: str
    span_id: str
    project_id: str
    destination: str
    event_time: datetime
    observed_at: datetime | None
    sampling: str
    logging_strategy: str | None

    @property
    def identity(self) -> tuple[str, ...]:
        if self.signal == "span":
            return (self.signal, self.trace_id, self.span_id)
        return (self.signal, self.event_id)

    @property
    def key(self) -> tuple[str, ...]:
        return (self.project_id, self.destination, *self.identity)


def _event(row: dict[str, Any], observed: bool) -> Event:
    signal = _text(row, "signal")
    if signal not in {"span", "log"}:
        raise ValueError("signal must be span or log")
    trace_id, span_id = _text(row, "trace_id"), _text(row, "span_id")
    if not TRACE.fullmatch(trace_id) or trace_id == "0" * 32:
        raise ValueError("trace_id must be a nonzero lowercase W3C trace ID")
    if not SPAN.fullmatch(span_id) or span_id == "0" * 16:
        raise ValueError("span_id must be a nonzero lowercase W3C span ID")
    event_time = _timestamp(row.get("event_time"), "event_time")
    observed_at = (
        _timestamp(row.get("observed_at"), "observed_at") if observed else None
    )
    if observed_at is not None and observed_at < event_time:
        raise ValueError("observed_at must not precede event_time")
    sampling = row.get("sampling_decision")
    if sampling is None:
        sampling = "UNKNOWN"
    if sampling not in {"KEEP", "DROP", "UNKNOWN"}:
        raise ValueError("sampling_decision must be KEEP, DROP, or UNKNOWN")
    strategy = row.get("logging_strategy")
    if strategy is not None and strategy not in STRATEGIES:
        raise ValueError("Unknown logging_strategy")
    return Event(
        signal,
        _text(row, "event_id"),
        trace_id,
        span_id,
        _text(row, "project_id"),
        _text(row, "destination"),
        event_time,
        observed_at,
        sampling,
        strategy,
    )


def _campaign_row(row: dict[str, Any], counters: dict[str, dict[str, int]]) -> None:
    for source, field, present in (
        ("scale_runner", "correlated", "client_trace_id" in row or "correlated" in row),
        ("benchmark", "trace_propagated", "trace_propagated" in row),
    ):
        if not present:
            continue
        value = row.get(field)
        if value is not None and not isinstance(value, bool):
            raise TypeError(f"{field} must be boolean or null")
        counters[source]["rows"] += 1
        if value is not None:
            counters[source]["observed"] += 1
            counters[source]["correlated"] += int(value)


def _summary(values: list[float], unit: str) -> dict[str, object]:
    return {
        "observations": len(values),
        f"mean_{unit}": mean(values) if values else None,
        f"max_{unit}": max(values) if values else None,
    }


def reconcile(
    rows: Iterable[dict[str, Any]],
    *,
    as_of: datetime,
    window_seconds: float,
    inventory_complete: bool = False,
    saturation_threshold: float = 0.85,
) -> dict[str, Any]:
    """Analyze campaign rows and explicit inventories at a fixed cutoff.

    A missing item is meaningful only relative to the caller's declared
    complete expected/observed inventories. Results never prove collector loss.
    """
    if (
        not isinstance(as_of, datetime)
        or as_of.tzinfo is None
        or as_of.utcoffset() is None
    ):
        raise ValueError("as_of must include a timezone")
    as_of = as_of.astimezone(UTC)
    window = timedelta(seconds=_number(window_seconds, "window_seconds"))
    threshold = _number(saturation_threshold, "saturation_threshold")
    if threshold > 1 or not isinstance(inventory_complete, bool):
        raise ValueError("Threshold must be <= 1 and inventory_complete boolean")
    expected: dict[tuple[str, ...], Event] = {}
    observed: dict[tuple[str, ...], Event] = {}
    event_ids: dict[tuple[str, ...], tuple[str, ...]] = {}
    snapshots: dict[str, list[tuple[datetime, int | None, float | None]]] = defaultdict(
        list
    )
    overheads: dict[str, tuple[float, float]] = {}
    recoveries: dict[str, float] = {}
    campaign: dict[str, dict[str, int]] = defaultdict(
        lambda: {"rows": 0, "observed": 0, "correlated": 0}
    )
    observed_count = 0
    duplicates = 0
    rows_read = 0
    for row in rows:
        rows_read += 1
        kind = row.get("record_type")
        if kind in {"expected", "observed"}:
            event = _event(row, observed=kind == "observed")
            if event.event_time > as_of or (
                event.observed_at is not None and event.observed_at > as_of
            ):
                continue
            id_key = (
                kind,
                event.project_id,
                event.destination,
                event.signal,
                event.event_id,
            )
            prior_identity = event_ids.get(id_key)
            if prior_identity is not None and prior_identity != event.identity:
                raise ValueError("An event ID identifies conflicting telemetry")
            event_ids[id_key] = event.identity
            if kind == "expected":
                if event.key in expected:
                    raise ValueError("Duplicate expected event at one destination")
                expected[event.key] = event
            else:
                observed_count += 1
                prior = observed.get(event.key)
                if prior is not None:
                    duplicates += 1
                    if event.event_time != prior.event_time:
                        raise ValueError("Duplicate event has conflicting event_time")
                    if event.signal == "log" and (
                        event.trace_id != prior.trace_id
                        or event.span_id != prior.span_id
                    ):
                        raise ValueError("Duplicate log has conflicting trace context")
                    if event.observed_at < prior.observed_at:
                        observed[event.key] = event
                else:
                    observed[event.key] = event
        elif kind == "collector_snapshot":
            timestamp = _timestamp(row.get("observed_at"), "observed_at")
            if timestamp > as_of:
                continue
            collector = _text(row, "collector_id")
            count = row.get("accepted_spans_total")
            if count is not None and (
                isinstance(count, bool) or not isinstance(count, int) or count < 0
            ):
                raise ValueError("accepted_spans_total must be a non-negative integer")
            utilization = row.get("utilization_rho")
            if utilization is not None:
                utilization = _number(utilization, "utilization_rho")
                if utilization > 1:
                    raise ValueError("utilization_rho must not exceed 1")
            snapshots[collector].append((timestamp, count, utilization))
        elif kind == "overhead_pair":
            timestamp = _timestamp(row.get("observed_at"), "observed_at")
            if timestamp > as_of:
                continue
            pair_id = _text(row, "pair_id")
            if pair_id in overheads:
                raise ValueError("Duplicate overhead pair_id")
            if (
                not isinstance(row.get("matched_conditions"), dict)
                or not row["matched_conditions"]
            ):
                raise ValueError("Overhead pairs require explicit matched_conditions")
            baseline = _number(row.get("baseline_latency_ms"), "baseline_latency_ms")
            if baseline == 0:
                raise ValueError("baseline_latency_ms must be positive")
            instrumented = _number(
                row.get("instrumented_latency_ms"), "instrumented_latency_ms"
            )
            overheads[pair_id] = (baseline, instrumented)
        elif kind == "recovery":
            incident = _text(row, "incident_id")
            start = _timestamp(row.get("incident_started_at"), "incident_started_at")
            end = _timestamp(row.get("recovered_at"), "recovered_at")
            if end < start:
                raise ValueError("recovered_at must not precede incident_started_at")
            if end <= as_of:
                if incident in recoveries:
                    raise ValueError("Duplicate incident_id")
                recoveries[incident] = (end - start).total_seconds()
        elif kind is None and (
            "client_trace_id" in row or "trace_propagated" in row or "correlated" in row
        ):
            _campaign_row(row, campaign)
        else:
            raise ValueError(f"Unsupported record type: {kind!r}")
    if not rows_read:
        raise ValueError("No telemetry rows found")
    for key in expected.keys() & observed.keys():
        if expected[key].event_time != observed[key].event_time:
            raise ValueError("Expected and observed event_time disagree")

    result: dict[str, Any] = {
        "scope": {
            "rows_read": rows_read,
            "as_of": as_of.isoformat(),
            "window_seconds": window_seconds,
            "inventory_complete_declared": inventory_complete,
            "limitation": "Missing evidence is not proof of actual collector loss.",
        }
    }
    mature_by_signal: dict[str, list[Event]] = {}
    for signal in ("span", "log"):
        entries = [event for event in expected.values() if event.signal == signal]
        mature = [event for event in entries if event.event_time + window <= as_of]
        kept = [event for event in mature if event.sampling == "KEEP"]
        missing = [event for event in kept if event.key not in observed]
        mature_by_signal[signal] = kept
        result[f"{signal}_loss_rate"] = {
            "expected_keep_mature": len(kept),
            "observed": len(kept) - len(missing),
            "unmatched_expectations": len(missing),
            "rate": _ratio(len(missing), len(kept)) if inventory_complete else None,
            "pending_window": len(entries) - len(mature),
            "sampling_drop_decisions": sum(
                event.sampling == "DROP" for event in mature
            ),
            "intentional_drop": (
                sum(
                    event.sampling == "DROP" and event.key not in observed
                    for event in mature
                )
                if inventory_complete
                else None
            ),
            "unknown_sampling": sum(event.sampling == "UNKNOWN" for event in mature),
            "late_observed": sum(
                event.key in observed
                and observed[event.key].observed_at > event.event_time + window
                for event in kept
            ),
            "dropped_but_observed": sum(
                event.sampling == "DROP" and event.key in observed for event in mature
            ),
        }

    traces: dict[tuple[str, str], list[Event]] = defaultdict(list)
    excluded_traces: set[tuple[str, str]] = set()
    for event in expected.values():
        if event.signal != "span":
            continue
        trace_key = (event.project_id, event.trace_id)
        if event.sampling == "UNKNOWN" or event.event_time + window > as_of:
            excluded_traces.add(trace_key)
        elif event.sampling == "KEEP":
            traces[trace_key].append(event)
    complete = [
        all(event.key in observed for event in events)
        for key, events in traces.items()
        if key not in excluded_traces
    ]
    result["trace_completeness"] = {
        "eligible_traces": len(complete),
        "complete_traces": sum(complete),
        "rate": _ratio(sum(complete), len(complete)) if inventory_complete else None,
        "excluded_unknown_or_pending_traces": len(excluded_traces),
    }
    result["event_duplication_rate"] = {
        "observations": observed_count,
        "duplicates": duplicates,
        "rate": _ratio(duplicates, observed_count),
        "identity": "span: project/destination/trace/span; log: project/destination/event",
    }

    logs = [
        (event, observed[event.key])
        for event in mature_by_signal["log"]
        if event.key in observed
    ]
    correlated = sum(
        actual.trace_id == event.trace_id and actual.span_id == event.span_id
        for event, actual in logs
    )
    request_correlation = {
        name: {
            **counts,
            "rate": _ratio(counts["correlated"], counts["observed"]),
        }
        for name, counts in sorted(campaign.items())
    }
    result["correlation_integrity"] = {
        "matched_logs": len(logs),
        "correct_log_context": correlated,
        "log_context_rate": _ratio(correlated, len(logs)),
        "request_observations_by_source": request_correlation,
    }
    latencies = [
        (event.observed_at - event.event_time).total_seconds() * 1000
        for event in observed.values()
        if event.observed_at is not None
    ]
    result["ingestion_latency_ms"] = {
        **_summary(latencies, "ms"),
        "definition": "observed_at minus event_time, not proof of backend ingestion",
    }

    observed_projects: dict[tuple[str, ...], set[str]] = defaultdict(set)

    def cross_project_identity(event: Event) -> tuple[str, ...]:
        if event.signal == "log":
            return (event.signal, event.event_id, event.trace_id, event.span_id)
        return event.identity

    for event in observed.values():
        observed_projects[cross_project_identity(event)].add(event.project_id)
    expected_projects: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for event in expected.values():
        expected_projects[cross_project_identity(event)].add(event.project_id)
    expected_routes: dict[tuple[str, ...], set[str]] = defaultdict(set)
    strategies: dict[tuple[str, ...], str] = {}
    for event in mature_by_signal["span"] + mature_by_signal["log"]:
        route_key = (event.project_id, *event.identity)
        expected_routes[route_key].add(event.destination)
        if event.logging_strategy:
            previous = strategies.get(route_key)
            if previous is not None and previous != event.logging_strategy:
                raise ValueError("Conflicting logging strategies for one event")
            strategies[route_key] = event.logging_strategy
    routes: dict[str, list[bool]] = defaultdict(list)
    for event in observed.values():
        route_key = (event.project_id, *event.identity)
        if route_key in expected_routes and route_key in strategies:
            routes[strategies[route_key]].append(
                event.destination in expected_routes[route_key]
            )
    all_routes = [value for entries in routes.values() for value in entries]
    result["routing_accuracy"] = {
        "observations": len(all_routes),
        "correct": sum(all_routes),
        "rate": _ratio(sum(all_routes), len(all_routes))
        if inventory_complete
        else None,
        "by_strategy": {
            name: {
                "observations": len(values),
                "correct": sum(values),
                "rate": _ratio(sum(values), len(values))
                if inventory_complete
                else None,
            }
            for name, values in sorted(routes.items())
        },
    }
    checked_projects = [
        project in expected_projects[identity]
        for identity, projects in observed_projects.items()
        if identity in expected_projects
        for project in projects
    ]
    result["cross_project_isolation"] = {
        "known_identity_project_observations": len(checked_projects),
        "projects_not_in_supplied_inventory": len(checked_projects)
        - sum(checked_projects),
        "unexpected_projects": (
            len(checked_projects) - sum(checked_projects)
            if inventory_complete
            else None
        ),
        "isolation_rate": (
            _ratio(sum(checked_projects), len(checked_projects))
            if inventory_complete
            else None
        ),
    }

    throughput = []
    utilization_values = []
    for collector, points in sorted(snapshots.items()):
        points.sort(key=lambda point: point[0])
        if any(a[0] == b[0] for a, b in pairwise(points)):
            raise ValueError("Collector snapshots must have distinct timestamps")
        utilization_values.extend(value for _, _, value in points if value is not None)
        counter_points = [
            (time, value) for time, value, _ in points if value is not None
        ]
        count_delta, duration, resets = 0, 0.0, 0
        for (start, before), (end, after) in pairwise(counter_points):
            if after < before:
                resets += 1
            else:
                count_delta += after - before
                duration += (end - start).total_seconds()
        throughput.append(
            {
                "collector_id": collector,
                "spans_per_second": count_delta / duration if duration else None,
                "observed_interval_seconds": duration,
                "counter_resets_skipped": resets,
            }
        )
    result["collector_throughput"] = {
        "per_collector": throughput,
        "limitation": "Resets hidden between snapshots cannot be detected.",
    }
    result["collector_saturation"] = {
        "observations": len(utilization_values),
        "threshold": threshold,
        "above_threshold": sum(value > threshold for value in utilization_values),
        "above_threshold_rate": _ratio(
            sum(value > threshold for value in utilization_values),
            len(utilization_values),
        ),
        "max_utilization_rho": max(utilization_values) if utilization_values else None,
    }
    overhead_ms = [
        instrumented - baseline for baseline, instrumented in overheads.values()
    ]
    overhead_pct = [
        (instrumented - baseline) / baseline * 100
        for baseline, instrumented in overheads.values()
    ]
    result["telemetry_overhead"] = {
        "matched_pairs": len(overheads),
        "mean_delta_ms": mean(overhead_ms) if overhead_ms else None,
        "mean_relative_pct": mean(overhead_pct) if overhead_pct else None,
    }
    result["recovery_time_s"] = _summary(list(recoveries.values()), "s")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument(
        "--as-of", required=True, help="ISO 8601 timestamp with timezone"
    )
    parser.add_argument("--window-seconds", type=float, required=True)
    parser.add_argument("--inventory-complete", action="store_true")
    parser.add_argument("--saturation-threshold", type=float, default=0.85)
    args = parser.parse_args(argv)
    result = reconcile(
        read_jsonl(args.inputs),
        as_of=_timestamp(args.as_of, "as_of"),
        window_seconds=args.window_seconds,
        inventory_complete=args.inventory_complete,
        saturation_threshold=args.saturation_threshold,
    )
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
