"""Describe sandbox chaos scenarios and analyze supplied observations.

This module never executes or schedules fault injection.
"""

import math
import os
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

SANDBOX = "t-mobile-geap-sbox"
SCENARIOS = (
    "collector_unavailable",
    "network_interruption",
    "high_network_latency",
    "cpu_saturation",
    "memory_saturation",
    "queue_overflow",
    "duplicate_events",
    "delayed_events",
    "endpoint_timeout",
    "mcp_server_failure",
    "unauthorized_request",
    "agent_termination",
)


@dataclass(frozen=True)
class TelemetryEvidence:
    """Caller-declared interval for an externally produced reconciliation report."""

    report: Mapping[str, Any]
    started_at: datetime
    finished_at: datetime
    source_ref: str


@dataclass(frozen=True)
class Window:
    phase: str
    started_at: datetime
    finished_at: datetime
    requests: int
    accepted: int
    http_p95_ms: float | None
    source_ref: str
    telemetry: TelemetryEvidence | None = None


@dataclass(frozen=True)
class RecoveryEvidence:
    incident_id: str
    recovered_at: datetime
    criteria: str
    source_ref: str


def _guard(project: str) -> None:
    if os.environ.get("ENVIRONMENT") != SANDBOX or project != SANDBOX:
        raise PermissionError("Chaos analysis is restricted to the declared sandbox")


def _scenario(name: str) -> None:
    if name not in SCENARIOS:
        raise ValueError(f"Unknown resilience scenario: {name!r}")


def _timestamp(value: object, field: str) -> datetime:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{field} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _iso_timestamp(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"{field} must be an ISO timestamp")
    try:
        return _timestamp(datetime.fromisoformat(value), field)
    except ValueError as error:
        raise ValueError(f"{field} must be a timezone-aware ISO timestamp") from error


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _count(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _number(value: object, field: str, *, maximum: float | None = None) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{field} must be a non-negative finite number")
    result = float(value)
    if maximum is not None and result > maximum:
        raise ValueError(f"{field} must be <= {maximum}")
    return result


def plan_scenario(name: str, *, project: str) -> dict[str, object]:
    """Validate an allowlisted scenario without executing or scheduling it."""
    _guard(project)
    _scenario(name)
    return {
        "scenario": name,
        "environment": SANDBOX,
        "project": project,
        "execution_enabled": False,
        "limitation": "Environment declarations do not independently verify cloud resources.",
    }


def _telemetry(
    evidence: TelemetryEvidence | None, start: datetime, end: datetime
) -> dict[str, object]:
    if evidence is None:
        return {
            "status": "UNOBSERVED",
            "unmatched_span_rate": None,
            "unmatched_log_rate": None,
        }
    if (
        _timestamp(evidence.started_at, "telemetry.started_at") != start
        or _timestamp(evidence.finished_at, "telemetry.finished_at") != end
    ):
        raise ValueError("Telemetry evidence interval must match its phase")
    reference = _text(evidence.source_ref, "telemetry.source_ref")
    report = evidence.report
    if not isinstance(report, Mapping):
        raise TypeError("telemetry report must be a mapping")
    scope = report.get("scope")
    spans, logs = report.get("span_loss_rate"), report.get("log_loss_rate")
    if (
        not isinstance(scope, Mapping)
        or not isinstance(spans, Mapping)
        or not isinstance(logs, Mapping)
    ):
        raise TypeError("Telemetry evidence must be a reconciler report")
    complete = scope.get("inventory_complete_declared")
    if not isinstance(complete, bool):
        raise TypeError("Telemetry inventory completeness must be explicit")
    if not complete:
        return {
            "status": "INCOMPLETE_INVENTORY",
            "unmatched_span_rate": None,
            "unmatched_log_rate": None,
            "source_ref": reference,
        }
    as_of = _iso_timestamp(scope.get("as_of"), "telemetry.as_of")
    window_seconds = _number(scope.get("window_seconds"), "telemetry.window_seconds")
    if as_of < end + timedelta(seconds=window_seconds):
        return {
            "status": "WINDOW_NOT_CLOSED",
            "unmatched_span_rate": None,
            "unmatched_log_rate": None,
            "source_ref": reference,
        }

    def signal(values: Mapping[str, Any]) -> dict[str, object]:
        pending = _count(values.get("pending_window"), "telemetry.pending_window")
        if pending:
            raise ValueError(
                "A closed phase cannot contain pending telemetry expectations"
            )
        eligible = _count(
            values.get("expected_keep_mature"), "telemetry.expected_keep_mature"
        )
        missing = _count(
            values.get("unmatched_expectations"), "telemetry.unmatched_expectations"
        )
        observed = _count(values.get("observed"), "telemetry.observed")
        unknown = _count(values.get("unknown_sampling"), "telemetry.unknown_sampling")
        if missing + observed != eligible:
            raise ValueError(
                "Observed and unmatched telemetry must equal eligible expectations"
            )
        rate = values.get("rate")
        if eligible == 0:
            if rate is not None:
                raise ValueError(
                    "Telemetry rate must be null without eligible expectations"
                )
            status = "NO_ELIGIBLE_EXPECTATIONS"
        else:
            rate = _number(rate, "telemetry.rate", maximum=1)
            if not math.isclose(rate, missing / eligible, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("Telemetry rate is inconsistent with its counts")
            status = "OBSERVED_KNOWN_KEEP_ONLY"
        return {
            "status": status,
            "unmatched_rate": rate,
            "eligible_expectations": eligible,
            "unknown_sampling": unknown,
        }

    span_result, log_result = signal(spans), signal(logs)
    return {
        "status": "RECONCILED",
        "span": span_result,
        "log": log_result,
        "unmatched_span_rate": span_result["unmatched_rate"],
        "unmatched_log_rate": log_result["unmatched_rate"],
        "source_ref": reference,
    }


def analyze_impact(
    name: str,
    windows: Sequence[Window],
    *,
    project: str,
    execution_id: str,
    incident_id: str,
    recovery: RecoveryEvidence | None = None,
) -> dict[str, Any]:
    """Compare baseline and fault windows; do not infer missing recovery or loss."""
    _guard(project)
    _scenario(name)
    _text(execution_id, "execution_id")
    _text(incident_id, "incident_id")
    phases: dict[str, dict[str, Any]] = {}
    for window in windows:
        if (
            window.phase not in {"baseline", "fault", "recovery"}
            or window.phase in phases
        ):
            raise ValueError("Each phase must be unique and recognized")
        start = _timestamp(window.started_at, "started_at")
        end = _timestamp(window.finished_at, "finished_at")
        if end <= start:
            raise ValueError("Each phase must have positive duration")
        requests = _count(window.requests, "requests")
        accepted = _count(window.accepted, "accepted")
        if accepted > requests:
            raise ValueError("accepted must not exceed requests")
        latency = (
            _number(window.http_p95_ms, "http_p95_ms")
            if window.http_p95_ms is not None
            else None
        )
        phases[window.phase] = {
            "phase": window.phase,
            "started_at": start,
            "finished_at": end,
            "requests": requests,
            "accepted": accepted,
            "acceptance_rate": accepted / requests if requests else None,
            "acceptance_status": "OBSERVED" if requests else "NO_REQUESTS",
            "http_p95_ms": latency,
            "source_ref": _text(window.source_ref, "source_ref"),
            "telemetry": _telemetry(window.telemetry, start, end),
        }
    if "baseline" not in phases or "fault" not in phases:
        raise ValueError("Baseline and fault windows are required")
    if phases["baseline"]["finished_at"] > phases["fault"]["started_at"]:
        raise ValueError("Baseline must end before the fault window")
    if (
        "recovery" in phases
        and phases["fault"]["finished_at"] > phases["recovery"]["started_at"]
    ):
        raise ValueError("Recovery must start after the fault window")
    mttr = None
    recovery_info = None
    if recovery is not None:
        if "recovery" not in phases:
            raise ValueError("Recovery evidence requires a recovery window")
        recovered_at = _timestamp(recovery.recovered_at, "recovered_at")
        if (
            not phases["recovery"]["started_at"]
            <= recovered_at
            <= phases["recovery"]["finished_at"]
        ):
            raise ValueError("Recovery evidence must fall within the recovery window")
        if recovery.incident_id != incident_id:
            raise ValueError("Recovery evidence must refer to the same incident")
        mttr = (recovered_at - phases["fault"]["started_at"]).total_seconds()
        recovery_info = {
            "incident_id": _text(recovery.incident_id, "recovery.incident_id"),
            "recovered_at": recovered_at.isoformat(),
            "criteria": _text(recovery.criteria, "recovery.criteria"),
            "source_ref": _text(recovery.source_ref, "recovery.source_ref"),
        }
    base, fault = phases["baseline"], phases["fault"]

    def delta(left: float | None, right: float | None) -> float | None:
        return right - left if left is not None and right is not None else None

    output_phases = [
        {
            **item,
            "started_at": item["started_at"].isoformat(),
            "finished_at": item["finished_at"].isoformat(),
        }
        for item in (
            phases[phase]
            for phase in ("baseline", "fault", "recovery")
            if phase in phases
        )
    ]
    return {
        "scenario": name,
        "environment": SANDBOX,
        "project": project,
        "execution_id": execution_id,
        "incident_id": incident_id,
        "phases": output_phases,
        "impact": {
            "acceptance_rate_fault_minus_baseline": delta(
                base["acceptance_rate"], fault["acceptance_rate"]
            ),
            "p95_ms_fault_minus_baseline": delta(
                base["http_p95_ms"], fault["http_p95_ms"]
            ),
            "unmatched_span_rate_fault_minus_baseline": delta(
                base["telemetry"]["unmatched_span_rate"],
                fault["telemetry"]["unmatched_span_rate"],
            ),
            "unmatched_log_rate_fault_minus_baseline": delta(
                base["telemetry"]["unmatched_log_rate"],
                fault["telemetry"]["unmatched_log_rate"],
            ),
        },
        "recovery": {"recovery_time_s": mttr, "evidence": recovery_info},
        "limitation": (
            "No fault is executed. Acceptance is not uptime; unmatched spans are "
            "relative to caller-declared reconciler evidence, not proof of actual "
            "collector loss. Recovery criteria, evidence intervals and resource "
            "identity must be verified externally."
        ),
    }


def summarize_recoveries(
    results: Sequence[Mapping[str, Any]], *, project: str
) -> dict[str, object]:
    """Mean observed recovery times for distinct incidents of one scenario."""
    _guard(project)
    if not results:
        raise ValueError("At least one resilience result is required")
    seen: set[str] = set()
    seen_executions: set[str] = set()
    scenario = None
    recovered: list[float] = []
    unobserved = 0
    for result in results:
        if result.get("environment") != SANDBOX or result.get("project") != SANDBOX:
            raise ValueError("Every result must declare the sandbox")
        execution = _text(result.get("execution_id"), "execution_id")
        incident = _text(result.get("incident_id"), "incident_id")
        if execution in seen_executions or incident in seen:
            raise ValueError("Duplicate execution_id or incident_id")
        seen_executions.add(execution)
        seen.add(incident)
        name = result.get("scenario")
        _scenario(name)
        if scenario is None:
            scenario = name
        elif scenario != name:
            raise ValueError("Recovery results must describe one scenario")
        recovery = result.get("recovery")
        if not isinstance(recovery, Mapping):
            raise TypeError("Every result must include recovery status")
        evidence, value = recovery.get("evidence"), recovery.get("recovery_time_s")
        if evidence is None and value is None:
            unobserved += 1
            continue
        if not isinstance(evidence, Mapping) or value is None:
            raise ValueError("Recovery time and evidence must appear together")
        if evidence.get("incident_id") != incident:
            raise ValueError("Recovery evidence must refer to the same incident")
        _text(evidence.get("criteria"), "recovery.criteria")
        _text(evidence.get("source_ref"), "recovery.source_ref")
        raw_phases = result.get("phases")
        if not isinstance(raw_phases, list) or any(
            not isinstance(item, Mapping) for item in raw_phases
        ):
            raise TypeError("Recovery results require phase evidence")
        phase_names = [item.get("phase") for item in raw_phases]
        if len(set(phase_names)) != len(phase_names):
            raise ValueError("Recovery phase names must be unique")
        phases = {item.get("phase"): item for item in raw_phases}
        if "fault" not in phases or "recovery" not in phases:
            raise ValueError("Recovered incidents require fault and recovery windows")
        fault_start = _iso_timestamp(
            phases["fault"].get("started_at"), "fault.started_at"
        )
        fault_end = _iso_timestamp(
            phases["fault"].get("finished_at"), "fault.finished_at"
        )
        recovery_start = _iso_timestamp(
            phases["recovery"].get("started_at"), "recovery.started_at"
        )
        recovery_end = _iso_timestamp(
            phases["recovery"].get("finished_at"), "recovery.finished_at"
        )
        recovered_at = _iso_timestamp(
            evidence.get("recovered_at"), "recovery.recovered_at"
        )
        elapsed = _number(value, "recovery_time_s")
        if (
            not fault_start < fault_end <= recovery_start <= recovery_end
            or not recovery_start <= recovered_at <= recovery_end
            or not math.isclose(
                elapsed, (recovered_at - fault_start).total_seconds(), abs_tol=1e-6
            )
        ):
            raise ValueError("Recovery duration is inconsistent with phase evidence")
        recovered.append(elapsed)
    return {
        "scenario": scenario,
        "observed_recoveries": len(recovered),
        "unobserved_recoveries": unobserved,
        "mttr_s": statistics.mean(recovered) if recovered else None,
        "limitation": (
            "Mean includes only observed recoveries; unrecovered or unobserved "
            "incidents are excluded and must not be interpreted as zero."
        ),
    }
