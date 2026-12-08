import functools
import re
from collections.abc import Callable

from app import settings

TRACE_FIELD = "logging.googleapis.com/trace"
SPAN_FIELD = "logging.googleapis.com/spanId"
SAMPLED_FIELD = "logging.googleapis.com/trace_sampled"

SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
CARD_PATTERN = re.compile(r"(?<![A-Za-z0-9])(?:\d[ -]?){12,18}\d(?![A-Za-z0-9])")
AWS_KEY_PATTERN = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
BEARER_PATTERN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{20,}=*")
PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----"
    r"(?:[\s\S]*?-----END (?:[A-Z]+ )?PRIVATE KEY-----|[\s\S]*\Z)"
)


# Formatos US de Faker: 555-123-4567, (555)123-4567, 555.123.4567, +1-..., 001-..., x123
PHONE_PATTERN = re.compile(
    r"(?<!\w)(?:\+?\d{1,3}[\s.-])?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}"
    r"(?:\s?(?:x|ext\.?)\s?\d{1,5})?(?!\w)",
    re.IGNORECASE,
)


def mask_pii(text: str) -> str:
    for pattern in (PRIVATE_KEY_PATTERN, AWS_KEY_PATTERN, BEARER_PATTERN):
        text = pattern.sub("[REDACTED_SECRET]", text)
    text = SSN_PATTERN.sub("[REDACTED_SSN]", text)
    text = EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)
    text = CARD_PATTERN.sub("[REDACTED_CARD]", text)
    return PHONE_PATTERN.sub("[REDACTED_PHONE]", text)


def count_pii(text: str) -> int:
    count = 0
    for pattern in (SSN_PATTERN, EMAIL_PATTERN, CARD_PATTERN, PHONE_PATTERN):
        text, matches = pattern.subn("[REDACTED]", text)
        count += matches
    return count


def redact_pii(
    build_record: Callable[..., dict[str, object]],
) -> Callable[..., dict[str, object]]:
    """Decorator: enmascara la PII de los argumentos antes de construir el log.

    La redacción ocurre sobre los datos de entrada, por lo que el registro final
    se arma después y los campos de correlación nunca se tocan ni se pierden.
    """

    @functools.wraps(build_record)
    def wrapper(**fields: object) -> dict[str, object]:
        masked = {
            key: mask_pii(value) if isinstance(value, str) else value
            for key, value in fields.items()
        }
        return build_record(**masked)

    return wrapper


@redact_pii
def build_log_record(
    *,
    severity: str,
    message: str,
    agent_id: str,
    team_id: str,
    tool_name: str | None,
    trace_id: str,
    span_id: str,
    logging_strategy: str | None = None,
    otel_strategy: str | None = None,
    mcp_had_spike: bool = False,
) -> dict[str, object]:
    project_id = settings.gcp_project_id()
    return {
        "severity": severity,
        "message": message,
        "agent_id": agent_id,
        "team_id": team_id,
        "project_id": project_id,
        "service_name": settings.otel_service_name(),
        "tool_name": tool_name,
        "logging_strategy": logging_strategy,
        "otel_strategy": otel_strategy,
        "mcp_had_spike": mcp_had_spike,
        TRACE_FIELD: f"projects/{project_id}/traces/{trace_id}",
        SPAN_FIELD: span_id,
        SAMPLED_FIELD: True,
    }


def strip_correlation(record: dict[str, object]) -> dict[str, object]:
    """Redacción post-logger: borra trace/spanId y degrada a textPayload."""
    return {"severity": record["severity"], "textPayload": record["message"]}
