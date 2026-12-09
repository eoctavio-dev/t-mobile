import asyncio
import logging
import os
import random
import re
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from google.auth.exceptions import GoogleAuthError
from opentelemetry.propagate import extract

from app import auth_context, dlp, metrics, settings, telemetry
from app.model import AgentProfile, ToolResult

logger = logging.getLogger("agent-observability-lab.mcp-client")
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/-]+=*", re.ASCII)


class InvalidMCPAuthToken(ValueError):
    pass


def forwarded_token(headers: Mapping[str, str]) -> str | None:
    if not settings.mcp_forward_auth():
        return None
    normalized = {key.lower(): value for key, value in headers.items()}
    if "x-mcp-auth-token" in normalized:
        value = normalized["x-mcp-auth-token"].strip()
        if value.lower().startswith("bearer "):
            value = value[7:].strip()
    else:
        parts = normalized.get("authorization", "").split(None, 1)
        if not parts or parts[0].lower() != "bearer":
            return None
        if len(parts) != 2:
            raise InvalidMCPAuthToken("Invalid MCP bearer token")
        value = parts[1].strip()
    if not TOKEN_PATTERN.fullmatch(value):
        raise InvalidMCPAuthToken("Invalid MCP bearer token")
    return value


TOOL_CATALOG: dict[str, dict[str, object]] = {
    "network_diagnostics": {"hops": 7, "packet_loss_pct": 0.4, "verdict": "degraded"},
    "capacity_report": {"cells_checked": 42, "utilization_pct": 71},
    "threat_intel": {"indicators_matched": 3, "severity": "medium"},
    "log_query": {"events_scanned": 1280, "anomalies": 2},
    "billing_lookup": {"open_invoices": 1, "balance_usd": 54.2},
    "fraud_score": {"score": 0.12, "decision": "approve"},
    "ticket_search": {"tickets_found": 4, "oldest_days": 6},
    "knowledge_base_search": {"articles_found": 5, "top_match": "KB-1024"},
}


@dataclass(frozen=True)
class ToolLatencyProfile:
    base_ms: float
    jitter_ms: float
    spike_probability: float
    spike_multiplier: float


# Latencia estocástica por herramienta: base ± jitter, con picos ocasionales.
TOOL_LATENCY: dict[str, ToolLatencyProfile] = {
    "network_diagnostics": ToolLatencyProfile(35, 15, 0.10, 5),
    "capacity_report": ToolLatencyProfile(30, 10, 0.05, 4),
    "threat_intel": ToolLatencyProfile(40, 10, 0.12, 5),
    "log_query": ToolLatencyProfile(30, 15, 0.08, 4),
    "billing_lookup": ToolLatencyProfile(25, 10, 0.06, 4),
    "fraud_score": ToolLatencyProfile(30, 15, 0.10, 5),
    "ticket_search": ToolLatencyProfile(20, 10, 0.05, 4),
    "knowledge_base_search": ToolLatencyProfile(25, 10, 0.05, 4),
}


def sample_latency(tool_name: str) -> tuple[float, bool]:
    """Devuelve (latencia_ms, hubo_pico) para la herramienta."""
    profile = TOOL_LATENCY[tool_name]
    latency = profile.base_ms + random.uniform(-profile.jitter_ms, profile.jitter_ms)
    had_spike = random.random() < profile.spike_probability
    if had_spike:
        latency *= profile.spike_multiplier
    return max(latency, 1.0), had_spike


async def _run_local_tool(
    tool_name: str,
    *,
    profile: AgentProfile,
    prompt: str,
    headers: dict[str, str],
    structured_logs: bool = True,
    arch_pattern: str = "unspecified",
    logging_strategy: str | None = None,
    otel_strategy: str | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    """Simula una llamada MCP; devuelve (resultado, registro de log emitido).

    Del lado de la herramienta el contexto se reconstruye solo desde `headers`,
    como ocurriría al cruzar el límite de proceso.
    """
    if tool_name not in TOOL_CATALOG:
        raise KeyError(f"Unknown MCP tool '{tool_name}'")

    parent = extract(headers)
    with telemetry.tracer.start_as_current_span(
        f"mcp.tool.{tool_name}", context=parent
    ) as span:
        span.set_attribute("agent.id", profile.agent_id)
        span.set_attribute("team.id", profile.team_id)
        span.set_attribute("mcp.tool", tool_name)
        if otel_strategy:
            span.set_attribute("otel.strategy", otel_strategy)
        if logging_strategy:
            span.set_attribute("logging.strategy", logging_strategy)
        span_context = span.get_span_context()
        trace_id = format(span_context.trace_id, "032x")
        span_id = format(span_context.span_id, "016x")

        started = time.perf_counter()
        latency_ms, had_spike = (
            (0.0, False) if settings.scale_mode() else sample_latency(tool_name)
        )
        span.set_attribute("mcp.tool.had_spike", had_spike)
        if not settings.scale_mode():
            await asyncio.sleep(latency_ms / 1000)
        else:
            latency_ms = (time.perf_counter() - started) * 1000

        record = dlp.build_log_record(
            severity="INFO",
            message=f"mcp tool call prompt={prompt}",
            agent_id=profile.agent_id,
            team_id=profile.team_id,
            tool_name=tool_name,
            trace_id=trace_id,
            span_id=span_id,
            logging_strategy=logging_strategy,
            otel_strategy=otel_strategy,
            mcp_had_spike=had_spike,
        )
        if not structured_logs:
            record = dlp.strip_correlation(record)
        telemetry.emit_log(record)

    metrics.record_tool(
        tool_name=tool_name,
        arch_pattern=arch_pattern,
        latency_ms=latency_ms,
        had_spike=had_spike,
    )
    result = {
        "tool": tool_name,
        "status": "success",
        "latency_ms": round(latency_ms, 2),
        "had_spike": had_spike,
        "result": TOOL_CATALOG[tool_name],
        "trace_id": trace_id,
        "span_id": span_id,
    }
    return result, record


class LocalMCPClient:
    async def run_tool(
        self,
        tool_name: str,
        *,
        profile: AgentProfile,
        prompt: str,
        headers: dict[str, str],
        structured_logs: bool = True,
        arch_pattern: str = "unspecified",
        logging_strategy: str | None = None,
        otel_strategy: str | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        return await _run_local_tool(
            tool_name,
            profile=profile,
            prompt=prompt,
            headers=headers,
            structured_logs=structured_logs,
            arch_pattern=arch_pattern,
            logging_strategy=logging_strategy,
            otel_strategy=otel_strategy,
        )


class RemoteHttpMCPClient:
    def __init__(self, server_url: str) -> None:
        parsed = urlsplit(server_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "MCP_SERVER_URL must be an HTTP(S) URL without credentials"
            )
        self.server_url = server_url.rstrip("/")
        self.parsed = parsed

    async def _resolve_mcp_bearer_token(
        self, forwarded: str | None = None
    ) -> str | None:
        token = (
            auth_context.get_forwarded_auth_token() or forwarded
            if settings.mcp_forward_auth()
            else None
        )
        token = token or os.getenv("MCP_AUTH_TOKEN")
        if token:
            if self.parsed.scheme != "https":
                raise ValueError("MCP bearer tokens require an HTTPS MCP_SERVER_URL")
            return token
        if self.parsed.scheme != "https":
            return None

        from google.auth.transport.requests import Request
        from google.oauth2.id_token import fetch_id_token

        try:
            return await asyncio.to_thread(fetch_id_token, Request(), self.server_url)
        except (GoogleAuthError, OSError, ValueError) as error:
            logger.warning(
                "Unable to obtain MCP identity token (%s)", type(error).__name__
            )
            return None

    async def run_tool(
        self,
        tool_name: str,
        *,
        profile: AgentProfile,
        prompt: str,
        headers: dict[str, str],
        structured_logs: bool = True,
        arch_pattern: str = "unspecified",
        logging_strategy: str | None = None,
        otel_strategy: str | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        forwarded = forwarded_token(headers)
        outbound_headers = {
            key: value
            for key, value in headers.items()
            if key.lower() not in {"authorization", "x-mcp-auth-token"}
        }
        token = await self._resolve_mcp_bearer_token(forwarded)
        if token:
            outbound_headers["Authorization"] = f"Bearer {token}"
        request_id = uuid.uuid4().hex
        metadata: dict[str, object] = {
            "agent_id": profile.agent_id,
            "team_id": profile.team_id,
            "structured_logs": structured_logs,
            "arch_pattern": arch_pattern,
            "logging_strategy": logging_strategy,
            "otel_strategy": otel_strategy,
        }
        for key in ("traceparent", "tracestate"):
            if key in headers:
                metadata[key] = headers[key]
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": {"prompt": prompt},
                "_meta": metadata,
            },
        }
        try:
            started = time.perf_counter()
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.post(
                    f"{self.server_url}/mcp/rpc", json=payload, headers=outbound_headers
                )
                response.raise_for_status()
                body = response.json()
            remote_latency = (time.perf_counter() - started) * 1000
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 403:
                raise
            logger.warning(
                "MCP server returned HTTP 403; executing tool locally instead"
            )
            result, record = await LocalMCPClient().run_tool(
                tool_name,
                profile=profile,
                prompt=prompt,
                headers=headers,
                structured_logs=structured_logs,
                arch_pattern=arch_pattern,
                logging_strategy=logging_strategy,
                otel_strategy=otel_strategy,
            )
            result["mcp_fallback"] = True
            result["mcp_fallback_reason"] = "remote_http_403"
            return result, record
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
            raise ValueError("Invalid MCP JSON-RPC response")
        if body.get("id") != request_id:
            raise ValueError("MCP JSON-RPC response ID does not match request")
        if "error" in body:
            error = body["error"]
            if (
                not isinstance(error, dict)
                or not isinstance(error.get("code"), int)
                or isinstance(error["code"], bool)
                or not isinstance(error.get("message"), str)
            ):
                raise ValueError("Invalid MCP JSON-RPC error")
            raise RuntimeError(
                f"MCP JSON-RPC error {error['code']}: {dlp.mask_pii(error['message'])}"
            )
        result = body.get("result")
        if not isinstance(result, dict):
            raise TypeError("MCP JSON-RPC response has no result")
        tool_result = ToolResult.model_validate(result.get("tool_result"))
        if settings.scale_mode():
            tool_result = tool_result.model_copy(
                update={"latency_ms": round(remote_latency, 2)}
            )
        record = result.get("log_payload")
        if (
            tool_result.tool != tool_name
            or not isinstance(record, dict)
            or result.get("mcp_trace_id") != tool_result.trace_id
            or not isinstance(result.get("mcp_span_id"), str)
        ):
            raise ValueError("MCP JSON-RPC response contains invalid tool data")
        metrics.record_tool(
            tool_name=tool_name,
            arch_pattern=arch_pattern,
            latency_ms=tool_result.latency_ms,
            had_spike=tool_result.had_spike,
        )
        return (
            tool_result.model_copy(
                update={
                    "mcp_trace_id": result["mcp_trace_id"],
                    "mcp_span_id": result["mcp_span_id"],
                }
            ).model_dump(),
            record,
        )


async def run_tool(
    tool_name: str,
    *,
    profile: AgentProfile,
    prompt: str,
    headers: dict[str, str],
    structured_logs: bool = True,
    arch_pattern: str = "unspecified",
    logging_strategy: str | None = None,
    otel_strategy: str | None = None,
) -> tuple[dict[str, object], dict[str, object]]:
    mode = os.getenv("MCP_MODE", "local").strip().lower()
    if mode == "local":
        client = LocalMCPClient()
    elif mode == "remote":
        client = RemoteHttpMCPClient(os.getenv("MCP_SERVER_URL", ""))
    else:
        raise ValueError("MCP_MODE must be local or remote")
    return await client.run_tool(
        tool_name,
        profile=profile,
        prompt=prompt,
        headers=headers,
        structured_logs=structured_logs,
        arch_pattern=arch_pattern,
        logging_strategy=logging_strategy,
        otel_strategy=otel_strategy,
    )
