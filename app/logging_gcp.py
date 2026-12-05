"""Salida JSON estructurada en stdout compatible con Cloud Logging (Cloud Run)."""

import json
import logging
import sys

SEVERITIES = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class CloudLoggingFormatter(logging.Formatter):
    """Una línea JSON por evento; conserva los campos que Cloud Logging mapea."""

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        try:
            payload = json.loads(message)
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            payload = {"message": message}
        if "severity" not in payload:
            payload["severity"] = (
                record.levelname if record.levelname in SEVERITIES else "INFO"
            )
        return json.dumps(payload, default=str)


def build_handler(stream: object = None) -> logging.Handler:
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(CloudLoggingFormatter())
    return handler
