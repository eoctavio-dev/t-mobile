"""Standalone JSON-RPC endpoint for the simulated MCP tools."""

import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from opentelemetry.context import Context
from opentelemetry.propagate import extract

from app import bigquery_sink, governance_views, mcp_tools, telemetry
from mcp_server import tools

app = FastAPI(lifespan=bigquery_sink.scale_lifespan)
logger = logging.getLogger("agent-observability-lab.mcp-server")


@app.get("/health")
def health() -> dict[str, str]:
    governance_views.emit_health()
    return {"status": "healthy", "service": "mock-mcp-server"}


def _error(request_id: object, code: int, message: str) -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


async def _dispatch(
    message: object, headers: dict[str, str]
) -> dict[str, object] | None:
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")
    request_id = message.get("id")
    if (
        message.get("jsonrpc") != "2.0"
        or not isinstance(message.get("method"), str)
        or (
            request_id is not None
            and (
                isinstance(request_id, bool)
                or not isinstance(request_id, (str, int, float))
            )
        )
    ):
        return _error(None, -32600, "Invalid Request")
    notification = "id" not in message
    method = message["method"]
    params = message.get("params", {})
    if not isinstance(params, dict):
        response = _error(request_id, -32602, "Invalid params")
    elif method == "tools/list":
        response = {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"tools": tools.list_tools()},
        }
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        metadata = params.get("_meta", {})
        if (
            not isinstance(name, str)
            or name not in mcp_tools.TOOL_CATALOG
            or not isinstance(arguments, dict)
            or not isinstance(metadata, dict)
            or any(
                key in metadata
                and metadata[key] is not None
                and not isinstance(metadata[key], str)
                for key in (
                    "agent_id",
                    "team_id",
                    "arch_pattern",
                    "logging_strategy",
                    "otel_strategy",
                    "traceparent",
                    "tracestate",
                )
            )
            or (
                "structured_logs" in metadata
                and not isinstance(metadata["structured_logs"], bool)
            )
        ):
            response = _error(request_id, -32602, "Invalid params")
        else:
            carrier = {
                key: headers[key] if key in headers else metadata[key]
                for key in ("traceparent", "tracestate")
                if key in headers or isinstance(metadata.get(key), str)
            }
            parent = extract(carrier, context=Context())
            try:
                with telemetry.tracer.start_as_current_span(
                    "mcp.rpc.tools_call", context=parent
                ) as span:
                    span.set_attribute("mcp.tool", name)
                    for metadata_key, attribute in (
                        ("agent_id", "agent.id"),
                        ("team_id", "team.id"),
                        ("otel_strategy", "otel.strategy"),
                        ("logging_strategy", "logging.strategy"),
                    ):
                        value = metadata.get(metadata_key)
                        if isinstance(value, str):
                            span.set_attribute(attribute, value)
                    result = await tools.call_tool(name, arguments, metadata)
                response = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except Exception as error:  # noqa: BLE001 - JSON-RPC server boundary
                logger.error("MCP tool execution failed (%s)", type(error).__name__)
                response = _error(request_id, -32603, "Internal error")
    else:
        response = _error(request_id, -32601, "Method not found")
    return None if notification else response


@app.post("/mcp/rpc")
async def rpc(request: Request) -> Response:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(_error(None, -32700, "Parse error"))
    headers = dict(request.headers)
    if isinstance(payload, list):
        if not payload:
            return JSONResponse(_error(None, -32600, "Invalid Request"))
        responses = [
            response
            for item in payload
            if (response := await _dispatch(item, headers)) is not None
        ]
        return JSONResponse(responses) if responses else Response(status_code=204)
    response = await _dispatch(payload, headers)
    return JSONResponse(response) if response is not None else Response(status_code=204)
