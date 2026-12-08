"""Vistas lógicas de eventos; no sustituyen autorización IAM por equipo."""

import json
import logging
import re
import threading
from collections import deque
from datetime import UTC, datetime

import google.auth
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from requests import RequestException

from app import dlp, logging_gcp, metrics, settings
from app.agents import AGENTS

logger = logging.getLogger("agent-observability-lab.governance")
event_logger = logging.getLogger("agent-observability-lab.governance-events")
event_logger.setLevel(logging.INFO)
event_logger.propagate = False
if not event_logger.handlers:
    event_logger.addHandler(logging_gcp.build_handler())
EVENT_CAPACITY = 5000
_events: deque[dict[str, object]] = deque(maxlen=EVENT_CAPACITY)
_export_events: deque[dict[str, object]] = deque(maxlen=EVENT_CAPACITY)
_lock = threading.Lock()
_sequence = 0
_teams = frozenset(profile.team_id for profile in AGENTS.values())
_evicted_teams: set[str] = set()
_ever_evicted = False
_sensitive_keys = {
    "authorization",
    "x_mcp_auth_token",
    "token",
    "access_token",
    "id_token",
}
_bearer = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]+=*")
_trace_values = {
    "trace_id": r"[0-9a-f]{32}",
    "span_id": r"[0-9a-f]{16}",
    dlp.TRACE_FIELD: r"(?:projects/[a-z0-9-]+/traces/)?[0-9a-f]{16,32}",
    dlp.SPAN_FIELD: r"(?:projects/[a-z0-9-]+/traces/)?[0-9a-f]{16,32}",
}


class GovernanceUnavailable(RuntimeError):
    pass


class CloudLoggingUnavailable(GovernanceUnavailable):
    pass


def capture(record: dict[str, object]) -> None:
    global _sequence, _ever_evicted
    if isinstance(record.get("team_id"), str):
        with _lock:
            _sequence += 1
            if len(_events) == EVENT_CAPACITY:
                _ever_evicted = True
                old_team = _events[0]["team_id"]
                if isinstance(old_team, str) and old_team in _teams:
                    _evicted_teams.add(old_team)
            _events.append(record.copy())
            _export_events.append(
                {
                    **record,
                    "_export_sequence": _sequence,
                    "_recorded_at": datetime.now(UTC).isoformat(),
                }
            )


def export_events(after: int) -> tuple[list[dict[str, object]], bool]:
    with _lock:
        events = [
            event.copy()
            for event in _export_events
            if event["_export_sequence"] > after
        ]
        dropped = bool(
            _export_events and _export_events[0]["_export_sequence"] > after + 1
        )
    return events, dropped


def emit_health() -> None:
    if settings.telemetry_backend() == "gcp":
        event_logger.info(
            json.dumps(
                {
                    "severity": "INFO",
                    "event_type": "governance_health",
                    "service_name": settings.otel_service_name(),
                }
            )
        )


def emit_request(
    *,
    team_id: str,
    agent_id: str,
    otel_strategy: str,
    trace_id: str,
    span_id: str,
    correlated: bool,
    structured: bool,
    redactions: int,
    tool_latencies: list[tuple[str, float]],
    mcp_fallback: bool,
) -> None:
    record = dlp.build_log_record(
        severity="INFO",
        message="governance request completed",
        agent_id=agent_id,
        team_id=team_id,
        tool_name=None,
        trace_id=trace_id,
        span_id=span_id,
        otel_strategy=otel_strategy,
    )
    if not structured:
        record.pop(dlp.TRACE_FIELD, None)
        record.pop(dlp.SPAN_FIELD, None)
        record.pop(dlp.SAMPLED_FIELD, None)
    record.update(
        event_type="governance_request",
        correlated=correlated and structured,
        dlp_redactions=redactions,
        mcp_fallback=mcp_fallback,
    )
    capture(record)
    if settings.telemetry_backend() == "gcp":
        event_logger.info(json.dumps(record))
        for tool_name, latency in tool_latencies:
            event_logger.info(
                json.dumps(
                    {
                        **record,
                        "event_type": "governance_mcp_call",
                        "tool_name": tool_name,
                        "mcp_latency_ms": latency,
                    }
                )
            )


def team_filter(team_id: str) -> str:
    return f'resource.type="cloud_run_revision" AND jsonPayload.team_id="{team_id}"'


def _cloud_events(
    team_id: str, limit: int | None = None
) -> tuple[list[dict[str, object]], bool]:
    project = settings.gcp_project_id()
    location = "global"
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", project):
        raise GovernanceUnavailable("Invalid GCP project ID")
    try:
        credentials, _ = google.auth.default(
            scopes=["https://www.googleapis.com/auth/logging.read"]
        )
        with AuthorizedSession(credentials) as session:
            records: list[dict[str, object]] = []
            seen_tokens: set[str] = set()
            page_token: str | None = None
            cap = limit if limit is not None else EVENT_CAPACITY
            while True:
                payload: dict[str, object] = {
                    "resourceNames": [
                        f"projects/{project}/locations/{location}/buckets/_Default/views/_AllLogs"
                    ],
                    "filter": team_filter(team_id),
                    "orderBy": "timestamp desc",
                    "pageSize": min(1000, cap - len(records)),
                }
                if page_token:
                    payload["pageToken"] = page_token
                response = session.post(
                    "https://logging.googleapis.com/v2/entries:list",
                    json=payload,
                    timeout=15,
                )
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, dict) or not isinstance(
                    body.get("entries", []), list
                ):
                    raise CloudLoggingUnavailable("Invalid Cloud Logging response")
                for entry in body.get("entries", []):
                    if not isinstance(entry, dict) or not isinstance(
                        entry.get("jsonPayload"), dict
                    ):
                        continue
                    record = entry["jsonPayload"]
                    if record.get("team_id") != team_id:
                        continue
                    if len(records) == cap:
                        return records, True
                    record = record.copy()
                    if isinstance(entry.get("trace"), str):
                        record[dlp.TRACE_FIELD] = entry["trace"]
                    if isinstance(entry.get("spanId"), str):
                        record[dlp.SPAN_FIELD] = entry["spanId"]
                    records.append(record)
                next_token = body.get("nextPageToken")
                if next_token is None or next_token == "":
                    return records, False
                if (
                    not isinstance(next_token, str)
                    or next_token in seen_tokens
                    or len(seen_tokens) >= 100
                ):
                    raise CloudLoggingUnavailable("Invalid Cloud Logging pagination")
                if len(records) == cap:
                    return records, True
                seen_tokens.add(next_token)
                page_token = next_token
    except (GoogleAuthError, RequestException, ValueError) as error:
        raise CloudLoggingUnavailable(
            f"Cloud Logging query failed ({type(error).__name__})"
        ) from error


def _memory_events(
    team_id: str, limit: int | None = None
) -> tuple[list[dict[str, object]], bool]:
    with _lock:
        records = [event.copy() for event in _events if event["team_id"] == team_id]
        truncated = team_id in _evicted_teams or (
            limit is not None and len(records) > limit
        )
    if limit is not None:
        records = records[-limit:]
    return records, truncated


def _is_trace_value(key: object, value: object) -> bool:
    return (
        isinstance(key, str)
        and key in _trace_values
        and isinstance(value, str)
        and re.fullmatch(_trace_values[key], value) is not None
    )


def _sanitize(value: object) -> object:
    if isinstance(value, str):
        return dlp.mask_pii(_bearer.sub("Bearer [REDACTED]", value))
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    if isinstance(value, dict):
        return {
            _sanitize(key) if isinstance(key, str) else key: "[REDACTED]"
            if isinstance(key, str) and key.lower().replace("-", "_") in _sensitive_keys
            else (item if _is_trace_value(key, item) else _sanitize(item))
            for key, item in value.items()
        }
    return value


def _count_unmasked(value: object) -> int:
    if isinstance(value, str):
        return dlp.count_pii(value)
    if isinstance(value, list):
        return sum(_count_unmasked(item) for item in value)
    if isinstance(value, dict):
        return sum(
            _count_unmasked(item)
            for key, item in value.items()
            if not _is_trace_value(key, item)
        )
    return 0


def overview() -> dict[str, object]:
    with _lock:
        records = [event.copy() for event in _events]
        truncated = _ever_evicted
    requests = [r for r in records if r.get("event_type") == "governance_request"]
    decisions = [r for r in records if r.get("event_type") == "model_armor_decision"]
    observed_fallback = [r for r in requests if isinstance(r.get("mcp_fallback"), bool)]
    triggered: dict[str, int] = {}
    for event in decisions:
        rule = event.get("rule_triggered")
        if isinstance(rule, str) and rule:
            safe_rule = str(_sanitize(rule))
            triggered[safe_rule] = triggered.get(safe_rule, 0) + 1

    teams = {}
    for team in sorted(_teams):
        events = [r for r in records if r.get("team_id") == team]
        team_requests = [r for r in requests if r.get("team_id") == team]
        leaks = sum(_count_unmasked(r) for r in events)
        teams[team] = {
            "event_count": len(events),
            "request_count": len(team_requests),
            "w3c_correlation_rate_pct": _rate(
                sum(r.get("correlated") is True for r in team_requests),
                len(team_requests),
            ),
            "pii_leaks": leaks,
            "compliance": (
                "LEAK_DETECTED"
                if leaks
                else "NO_DETECTED_LEAKS"
                if events
                else "NO_DATA"
            ),
        }
    return {
        "source": "instance_memory",
        "truncated": truncated,
        "total_requests": len(requests),
        "w3c_correlation_rate_pct": _rate(
            sum(r.get("correlated") is True for r in requests), len(requests)
        ),
        "pii_leaks_total": sum(_count_unmasked(r) for r in records),
        "mcp_fallback_rate_pct": _rate(
            sum(r["mcp_fallback"] is True for r in observed_fallback),
            len(observed_fallback),
        ),
        "mcp_fallback_observed_requests": len(observed_fallback),
        "model_armor": {
            "allowed_count": sum(r.get("verdict") == "ALLOWED" for r in decisions),
            "blocked_count": sum(r.get("verdict") == "BLOCKED" for r in decisions),
            "flagged_count": sum(r.get("verdict") == "FLAGGED" for r in decisions),
            "top_triggered_rules": [
                {"rule": rule, "count": count}
                for rule, count in sorted(
                    triggered.items(), key=lambda item: (-item[1], item[0])
                )[:10]
            ],
            "recent_events": [_sanitize(r) for r in reversed(decisions[-10:])],
        },
        "teams": teams,
        "metrics_by_pattern": metrics.summary(),
    }


def _rate(part: int, total: int) -> float | None:
    return round(100 * part / total, 2) if total else None


def team_view(team_id: str, *, limit: int | None = None) -> dict[str, object]:
    if team_id not in _teams:
        raise KeyError(team_id)
    if limit is not None and not 1 <= limit <= EVENT_CAPACITY:
        raise ValueError(f"limit must be between 1 and {EVENT_CAPACITY}")
    if settings.telemetry_backend() == "gcp":
        try:
            records, truncated = _cloud_events(team_id, limit)
            source = "cloud_logging_default"
        except CloudLoggingUnavailable as error:
            logger.warning("%s; using instance_memory", error)
            records, truncated = _memory_events(team_id, limit)
            source = "instance_memory"
    else:
        records, truncated = _memory_events(team_id, limit)
        source = "instance_memory"
    correlated_traces = {
        record[dlp.TRACE_FIELD]
        for record in records
        if record.get("event_type") == "governance_request"
        and record.get("correlated") is True
        and isinstance(record.get(dlp.TRACE_FIELD), str)
    }
    correlated = sum(
        isinstance(record.get(dlp.TRACE_FIELD), str)
        and record.get(dlp.TRACE_FIELD) in correlated_traces
        for record in records
    )
    leaks = sum(_count_unmasked(record) for record in records)
    safe_records = [_sanitize(record) for record in records]
    project = settings.gcp_project_id()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", project):
        raise GovernanceUnavailable("Invalid GCP project ID")
    return {
        "team_id": team_id,
        "total_events": len(records),
        "correlated_events": correlated,
        "correlation_rate_pct": round(100 * correlated / len(records), 2)
        if records
        else 0.0,
        "pii_leaks_detected": leaks,
        "records": safe_records,
        "source": source,
        "truncated": truncated,
        "cloud_logging_filter": team_filter(team_id),
        "log_analytics_sql": (
            f"SELECT * FROM `{project}.global._Default._AllLogs` "
            f"WHERE JSON_VALUE(json_payload.team_id) = '{team_id}'"
        ),
    }
