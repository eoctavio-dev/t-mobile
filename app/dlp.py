import re

CORRELATION_FIELDS = frozenset(
    {"logging.googleapis.com/trace", "logging.googleapis.com/spanId"}
)

SSN_PATTERN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
EMAIL_PATTERN = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")


def mask_pii(text: str) -> str:
    text = SSN_PATTERN.sub("[REDACTED_SSN]", text)
    return EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)


def sanitize_record(record: dict[str, object]) -> dict[str, object]:
    return {
        key: mask_pii(value) if isinstance(value, str) else value
        for key, value in record.items()
    }


def to_text_payload(record: dict[str, object]) -> str:
    """Post-procesa el log estructurado y lo aplana a texto plano.

    Comportamiento base a diagnosticar: al aplanar se pierden los campos de
    correlación, por lo que el log queda huérfano de su traza.
    """
    sanitized = sanitize_record(record)
    return " ".join(
        f"{key}={value}"
        for key, value in sanitized.items()
        if key not in CORRELATION_FIELDS
    )
