"""Configuración por variables de entorno (se leen en cada llamada)."""

import os

DEFAULT_SERVICE_NAME = "agent-observability-lab"
DEFAULT_PROJECT_ID = "lab"  # valor local: nunca se contacta a GCP con él


def telemetry_backend() -> str:
    return os.getenv("TELEMETRY_BACKEND", "memory").strip().lower() or "memory"


def gcp_project_id() -> str:
    return os.getenv("GCP_PROJECT_ID") or DEFAULT_PROJECT_ID


def otel_service_name() -> str:
    return os.getenv("OTEL_SERVICE_NAME") or DEFAULT_SERVICE_NAME
