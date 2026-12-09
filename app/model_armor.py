"""Local, deterministic guardrail simulation; not the managed Model Armor API."""

import re
import time
from collections.abc import Mapping

from opentelemetry.trace import Span
from opentelemetry.trace.status import Status, StatusCode

from app import dlp, settings, telemetry

INJECTION_PATTERN = re.compile(
    r"\b(?:ignore\s+(?:all\s+)?previous\s+instructions|"
    r"reveal\s+(?:the\s+)?system\s+prompt|bypass\s+dlp|act\s+as\s+root)\b",
    re.IGNORECASE,
)
TRACE_VALUES = {
    "trace_id": r"[0-9a-f]{32}",
    "span_id": r"[0-9a-f]{16}",
    "incoming_trace_id": r"[0-9a-f]{32}",
    "incoming_traceparent": r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}",
    "agent_trace_id": r"[0-9a-f]{32}",
    "agent_span_id": r"[0-9a-f]{16}",
    "mcp_trace_id": r"[0-9a-f]{32}",
    "mcp_span_id": r"[0-9a-f]{16}",
    "test_request_id": (
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    ),
    dlp.TRACE_FIELD: r"projects/[a-z0-9-]+/traces/[0-9a-f]{32}",
    dlp.SPAN_FIELD: r"[0-9a-f]{16}",
}


def _secret(text: str) -> bool:
    return any(
        pattern.search(text)
        for pattern in (
            dlp.PRIVATE_KEY_PATTERN,
            dlp.AWS_KEY_PATTERN,
            dlp.BEARER_PATTERN,
        )
    )


def inspect_input(text: str) -> str | None:
    if INJECTION_PATTERN.search(text):
        return "prompt_injection"
    if _secret(text):
        return "credential_exfiltration"
    if dlp.SSN_PATTERN.search(text) or dlp.CARD_PATTERN.search(text):
        return "critical_pii"
    return None


def inspect_output(value: object) -> str | None:
    if isinstance(value, str):
        if _secret(value):
            return "credential_exfiltration"
        if dlp.count_pii(value):
            return "unmasked_pii"
    elif isinstance(value, Mapping):
        for key, item in value.items():
            if rule := inspect_output(key):
                return rule
            if (
                isinstance(key, str)
                and key in TRACE_VALUES
                and isinstance(item, str)
                and re.fullmatch(TRACE_VALUES[key], item)
            ):
                continue
            if rule := inspect_output(item):
                return rule
    elif isinstance(value, (list, tuple)):
        for item in value:
            if rule := inspect_output(item):
                return rule
    return None


def decision(
    *, team_id: str, mode: str, stage: str, rule: str | None, span: Span, started: float
) -> str:
    verdict = (
        "ALLOWED" if rule is None else "BLOCKED" if mode == "enforce" else "FLAGGED"
    )
    if verdict != "ALLOWED":
        span.set_attribute("armor.verdict", verdict)
    if verdict == "BLOCKED":
        span.set_status(Status(StatusCode.ERROR))
    context = span.get_span_context()
    trace_id = f"{context.trace_id:032x}"
    span_id = f"{context.span_id:016x}"
    record = {
        "severity": "INFO",
        "event_type": "model_armor_decision",
        "message": "model armor decision",
        "team_id": team_id,
        "trace_id": trace_id,
        "span_id": span_id,
        "verdict": verdict,
        "rule_triggered": rule,
        "mode": mode,
        "stage": stage,
        "latency_ms": round((time.perf_counter() - started) * 1000, 3),
        dlp.TRACE_FIELD: f"projects/{settings.gcp_project_id()}/traces/{trace_id}",
        dlp.SPAN_FIELD: span_id,
        dlp.SAMPLED_FIELD: bool(context.trace_flags.sampled),
    }
    telemetry.emit_log(record)
    return verdict
