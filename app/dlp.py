import functools
import re
from collections.abc import Callable

TRACE_FIELD = "logging.googleapis.com/trace"
SPAN_FIELD = "logging.googleapis.com/spanId"
GCP_PROJECT = "lab"

SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def mask_pii(text: str) -> str:
    text = SSN_PATTERN.sub("[REDACTED_SSN]", text)
    return EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)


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
) -> dict[str, object]:
    return {
        "severity": severity,
        "message": message,
        "agent_id": agent_id,
        "team_id": team_id,
        "tool_name": tool_name,
        TRACE_FIELD: f"projects/{GCP_PROJECT}/traces/{trace_id}",
        SPAN_FIELD: span_id,
    }
