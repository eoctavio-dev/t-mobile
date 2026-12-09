"""Configuración por variables de entorno (se leen en cada llamada)."""

import os

DEFAULT_SERVICE_NAME = "agent-observability-lab"
DEFAULT_PROJECT_ID = "lab"  # valor local: nunca se contacta a GCP con él


def telemetry_backend() -> str:
    return os.getenv("TELEMETRY_BACKEND", "memory").strip().lower() or "memory"


def enable_cloud_trace() -> bool:
    value = os.getenv("ENABLE_CLOUD_TRACE", "true").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("ENABLE_CLOUD_TRACE must be true or false")
    return value == "true"


def enable_otel_collector() -> bool:
    value = os.getenv("ENABLE_OTEL_COLLECTOR", "false").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("ENABLE_OTEL_COLLECTOR must be true or false")
    return value == "true"


def scale_mode() -> bool:
    value = os.getenv("SCALE_MODE", "false").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("SCALE_MODE must be true or false")
    return value == "true"


def enable_cloud_monitoring() -> bool:
    value = os.getenv("ENABLE_CLOUD_MONITORING", "false").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("ENABLE_CLOUD_MONITORING must be true or false")
    return value == "true"


def mcp_forward_auth() -> bool:
    value = os.getenv("MCP_FORWARD_AUTH", "true").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("MCP_FORWARD_AUTH must be true or false")
    return value == "true"


def gcp_project_id() -> str:
    return os.getenv("GCP_PROJECT_ID") or DEFAULT_PROJECT_ID


def otel_service_name() -> str:
    return os.getenv("OTEL_SERVICE_NAME") or DEFAULT_SERVICE_NAME
