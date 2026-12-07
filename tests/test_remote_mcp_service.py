import asyncio
import json
import os
import tempfile
import unittest
from typing import NoReturn
from unittest import mock

import httpx
from google.auth.exceptions import DefaultCredentialsError

from app import auth_context, dlp, mcp_tools, metrics, telemetry
from app.agents import AGENTS
from app.main import app as agent_app
from app.synthetic_generator import SyntheticPrompt
from mcp_server.main import app as mcp_app

TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{TRACE_ID}-00f067aa0ba902b7-01"


class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=mcp_app), base_url="http://mcp"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_health_and_tool_list(self) -> None:
        response = await self.client.get("/health")
        self.assertEqual(response.json()["service"], "mock-mcp-server")
        response = await self.client.post(
            "/mcp/rpc", json={"jsonrpc": "2.0", "id": 7, "method": "tools/list"}
        )
        self.assertEqual(response.json()["id"], 7)
        names = {tool["name"] for tool in response.json()["result"]["tools"]}
        self.assertEqual(names, set(mcp_tools.TOOL_CATALOG))

    async def test_call_uses_header_or_metadata_and_sanitizes_arguments(self) -> None:
        arguments = {
            "prompt": "mail jane.doe@example.com, ssn 123-45-6789",
            "nested": {"phone": "555-123-4567"},
        }
        for headers, meta in (
            ({"traceparent": TRACEPARENT, "tracestate": "vendor=value"}, {}),
            ({}, {"traceparent": TRACEPARENT, "tracestate": "vendor=value"}),
            (
                {"traceparent": TRACEPARENT, "tracestate": "vendor=value"},
                {
                    "traceparent": "00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-aaaaaaaaaaaaaaaa-01",
                    "tracestate": "other=value",
                },
            ),
        ):
            payload = {
                "jsonrpc": "2.0",
                "id": "call",
                "method": "tools/call",
                "params": {
                    "name": "billing_lookup",
                    "arguments": arguments,
                    "_meta": meta,
                },
            }
            telemetry.span_exporter.clear()
            with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
                response = await self.client.post(
                    "/mcp/rpc", json=payload, headers=headers
                )
            body = response.json()
            result = body["result"]
            self.assertEqual(result["mcp_trace_id"], TRACE_ID)
            self.assertNotEqual(result["mcp_span_id"], "00f067aa0ba902b7")
            span = next(
                span
                for span in telemetry.span_exporter.get_finished_spans()
                if span.name == "mcp.rpc.tools_call"
            )
            self.assertEqual(span.parent.trace_state.get("vendor"), "value")
            for secret in ("jane.doe@example.com", "123-45-6789", "555-123-4567"):
                self.assertNotIn(secret, "\n".join(captured.output))
                self.assertNotIn(secret, json.dumps(result))
            self.assertIn(dlp.TRACE_FIELD, result["log_payload"])

    async def test_json_rpc_errors_and_notifications(self) -> None:
        cases = [
            ({"jsonrpc": "2.0", "id": 1, "method": "missing"}, -32601),
            (
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "unknown"},
                },
                -32602,
            ),
            ({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": []}, -32602),
            (
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "billing_lookup",
                        "_meta": {"structured_logs": "yes"},
                    },
                },
                -32602,
            ),
            ({"id": 5, "method": "tools/list"}, -32600),
            ([], -32600),
        ]
        for payload, code in cases:
            with self.subTest(payload=payload):
                result = await self.client.post("/mcp/rpc", json=payload)
                self.assertEqual(result.json()["error"]["code"], code)
        result = await self.client.post("/mcp/rpc", content=b"{")
        self.assertEqual(result.json()["error"]["code"], -32700)
        result = await self.client.post(
            "/mcp/rpc", json={"jsonrpc": "2.0", "method": "tools/list"}
        )
        self.assertEqual(result.status_code, 204)
        result = await self.client.post(
            "/mcp/rpc",
            json=[
                {"jsonrpc": "2.0", "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 8, "method": "tools/list"},
            ],
        )
        self.assertEqual(len(result.json()), 1)
        self.assertEqual(result.json()[0]["id"], 8)

    async def test_internal_failure_returns_safe_json_rpc_error(self) -> None:
        with (
            mock.patch(
                "mcp_server.tools.call_tool",
                side_effect=RuntimeError("jane.doe@example.com"),
            ),
            self.assertLogs(
                "agent-observability-lab.mcp-server", level="ERROR"
            ) as logs,
        ):
            result = await self.client.post(
                "/mcp/rpc",
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "billing_lookup"},
                },
            )
        self.assertEqual(result.json()["error"]["code"], -32603)
        self.assertNotIn("jane.doe@example.com", result.text + "".join(logs.output))


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_to_remote_service_preserves_or_breaks_context(self) -> None:
        real_client = httpx.AsyncClient
        agent = real_client(
            transport=httpx.ASGITransport(app=agent_app), base_url="http://agent"
        )

        def remote_client(**kwargs: object) -> httpx.AsyncClient:
            return real_client(transport=httpx.ASGITransport(app=mcp_app), **kwargs)

        with (
            mock.patch.dict(
                os.environ, {"MCP_MODE": "remote", "MCP_SERVER_URL": "http://mcp"}
            ),
            mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=remote_client),
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
        ):
            async with agent:
                for strategy, correlated, agent_propagated in (
                    ("w3c_full_otel", True, True),
                    ("partial_otel", False, True),
                    ("broken_otel", False, False),
                ):
                    telemetry.span_exporter.clear()
                    response = await agent.post(
                        "/agentes/agent-payments-0001/invoke",
                        headers={
                            "traceparent": TRACEPARENT,
                            "tracestate": "vendor=value",
                            "X-Otel-Strategy": strategy,
                        },
                        json={"prompt": "invoice for jane.doe@example.com"},
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    result = response.json()
                    debug = result["telemetry_debug"]
                    self.assertIs(debug["correlated"], correlated)
                    self.assertEqual(
                        debug["agent_trace_id"] == TRACE_ID, agent_propagated
                    )
                    for tool in result["tools_executed"]:
                        self.assertEqual(
                            tool["mcp_trace_id"] == debug["agent_trace_id"], correlated
                        )
                        self.assertNotEqual(tool["mcp_span_id"], debug["agent_span_id"])
                    spans = telemetry.span_exporter.get_finished_spans()
                    rpc = next(
                        span for span in spans if span.name == "mcp.rpc.tools_call"
                    )
                    if correlated:
                        self.assertEqual(
                            format(rpc.parent.span_id, "016x"), debug["agent_span_id"]
                        )
                        self.assertEqual(rpc.parent.trace_state.get("vendor"), "value")
                    else:
                        self.assertIsNone(rpc.parent)

    async def test_remote_errors_are_not_silently_ignored(self) -> None:
        async def reject(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, request=request)

        real_client = httpx.AsyncClient
        with mock.patch(
            "app.mcp_tools.httpx.AsyncClient",
            side_effect=lambda **kwargs: real_client(
                transport=httpx.MockTransport(reject), **kwargs
            ),
        ):
            client = mcp_tools.RemoteHttpMCPClient("http://mcp")
            with self.assertRaises(httpx.HTTPStatusError):
                await client.run_tool(
                    "billing_lookup",
                    profile=AGENTS["agent-payments-0001"],
                    prompt="invoice",
                    headers={},
                )

        async def connection_failure(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("unavailable", request=request)

        with (
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(connection_failure), **kwargs
                ),
            ),
            self.assertRaises(httpx.ConnectError),
        ):
            await mcp_tools.RemoteHttpMCPClient("http://mcp").run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={},
            )

        async def rpc_error(request: httpx.Request) -> httpx.Response:
            request_id = json.loads(request.content)["id"]
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": "Method not found"},
                },
            )

        with (
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(rpc_error), **kwargs
                ),
            ),
            self.assertRaisesRegex(RuntimeError, "MCP JSON-RPC error"),
        ):
            await mcp_tools.RemoteHttpMCPClient("http://mcp").run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={},
            )

    async def test_invalid_remote_mode_url_and_rpc_response_fail(self) -> None:
        with (
            mock.patch.dict(os.environ, {"MCP_MODE": "invalid"}),
            self.assertRaisesRegex(ValueError, "MCP_MODE"),
        ):
            await mcp_tools.run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={},
            )
        for url in ("", "ftp://mcp", "https://user:password@mcp", "https://mcp/?q=1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                mcp_tools.RemoteHttpMCPClient(url)

        async def bad_response(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": "wrong", "result": {}}
            )

        real_client = httpx.AsyncClient
        with (
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(bad_response), **kwargs
                ),
            ),
            self.assertRaisesRegex(ValueError, "ID does not match"),
        ):
            await mcp_tools.RemoteHttpMCPClient("http://mcp").run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={},
            )

    async def test_token_selection_and_missing_credentials(self) -> None:
        with mock.patch.dict(os.environ, {"MCP_AUTH_TOKEN": "example"}):
            self.assertEqual(
                await mcp_tools.RemoteHttpMCPClient(
                    "https://mcp.example"
                )._resolve_mcp_bearer_token(),
                "example",
            )
            with self.assertRaises(ValueError):
                await mcp_tools.RemoteHttpMCPClient(
                    "http://mcp"
                )._resolve_mcp_bearer_token()
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "google.oauth2.id_token.fetch_id_token", return_value="identity-token"
            ) as fetch,
        ):
            for url in ("https://service.run.app", "https://mcp.example"):
                token = await mcp_tools.RemoteHttpMCPClient(
                    url
                )._resolve_mcp_bearer_token()
                self.assertEqual(token, "identity-token")
                self.assertEqual(fetch.call_args.args[1], url)
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "google.oauth2.id_token.fetch_id_token",
                side_effect=DefaultCredentialsError("no ADC"),
            ) as fetch,
            self.assertLogs(mcp_tools.logger, level="WARNING"),
        ):
            token = await mcp_tools.RemoteHttpMCPClient(
                "https://service.run.app"
            )._resolve_mcp_bearer_token()
            self.assertIsNone(token)
            self.assertEqual(fetch.call_args.args[1], "https://service.run.app")

    async def test_remote_request_carries_bearer_and_trace_metadata(self) -> None:
        captured: list[httpx.Request] = []

        async def reject(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(401, request=request)

        real_client = httpx.AsyncClient
        with (
            mock.patch.dict(os.environ, {"MCP_AUTH_TOKEN": "example"}),
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(reject), **kwargs
                ),
            ),
            self.assertRaises(httpx.HTTPStatusError),
        ):
            await mcp_tools.RemoteHttpMCPClient("https://mcp.example").run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={"traceparent": TRACEPARENT, "tracestate": "vendor=value"},
            )
        request = captured[0]
        self.assertEqual(request.headers["authorization"], "Bearer example")
        self.assertEqual(request.headers["traceparent"], TRACEPARENT)
        metadata = json.loads(request.content)["params"]["_meta"]
        self.assertEqual(metadata["traceparent"], TRACEPARENT)
        self.assertEqual(metadata["tracestate"], "vendor=value")

    async def test_forbidden_falls_back_to_local_without_false_remote_correlation(
        self,
    ) -> None:
        captured: list[httpx.Request] = []

        async def reject(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(403, request=request)

        real_client = httpx.AsyncClient
        agent = real_client(
            transport=httpx.ASGITransport(app=agent_app), base_url="http://agent"
        )
        metrics.configure()
        with (
            mock.patch.dict(
                os.environ,
                {
                    "MCP_MODE": "remote",
                    "MCP_SERVER_URL": "https://service.run.app",
                },
                clear=True,
            ),
            mock.patch(
                "google.oauth2.id_token.fetch_id_token", return_value="identity-token"
            ) as fetch,
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(reject), **kwargs
                ),
            ),
            self.assertLogs(mcp_tools.logger, level="WARNING") as warnings,
            self.assertLogs(telemetry.mcp_logger, level="INFO") as logs,
        ):
            async with agent:
                for strategy, same_trace in (
                    ("w3c_full_otel", True),
                    ("partial_otel", False),
                ):
                    telemetry.span_exporter.clear()
                    response = await agent.post(
                        "/agentes/agent-payments-0001/invoke",
                        headers={
                            "traceparent": TRACEPARENT,
                            "X-Otel-Strategy": strategy,
                        },
                        json={"prompt": "invoice for jane.doe@example.com"},
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    result = response.json()
                    debug = result["telemetry_debug"]
                    self.assertFalse(debug["correlated"])
                    self.assertTrue(debug["mcp_fallback"])
                    self.assertEqual(debug["mcp_fallback_reason"], "remote_http_403")
                    for tool in result["tools_executed"]:
                        self.assertTrue(tool["mcp_fallback"])
                        self.assertEqual(tool["mcp_fallback_reason"], "remote_http_403")
                        self.assertIsNone(tool["mcp_trace_id"])
                        self.assertIsNone(tool["mcp_span_id"])
                        self.assertEqual(tool["trace_id"] == TRACE_ID, same_trace)
                    spans = telemetry.span_exporter.get_finished_spans()
                    agent_span = next(
                        span for span in spans if span.name == "agent.invoke"
                    )
                    self.assertTrue(agent_span.attributes["mcp.local_fallback"])
        self.assertEqual(len(captured), 4)
        self.assertTrue(
            all(
                request.headers["authorization"] == "Bearer identity-token"
                for request in captured
            )
        )
        self.assertTrue(
            all(request.headers.get("traceparent") for request in captured[:2])
        )
        self.assertTrue(
            all("traceparent" not in request.headers for request in captured[2:])
        )
        self.assertEqual(fetch.call_args.args[1], "https://service.run.app")
        self.assertEqual(len(warnings.output), 4)
        self.assertNotIn("jane.doe@example.com", "\n".join(logs.output))
        summary = metrics.summary()
        for strategy in ("w3c_full_otel", "partial_otel"):
            pattern = f"hybrid_log_views+{strategy}"
            self.assertEqual(summary[pattern]["telemetry_loss"]["mcp_access_denied"], 2)

    async def test_benchmark_does_not_count_local_fallback_as_remote_correlation(
        self,
    ) -> None:
        async def reject(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, request=request)

        real_client = httpx.AsyncClient
        agent = real_client(
            transport=httpx.ASGITransport(app=agent_app), base_url="http://agent"
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {
                    "MCP_MODE": "remote",
                    "MCP_SERVER_URL": "http://mcp",
                    "DATASET_DIR": tmp,
                },
            ),
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: (
                    real_client(**kwargs)
                    if "transport" in kwargs
                    else real_client(transport=httpx.MockTransport(reject), **kwargs)
                ),
            ),
            mock.patch("app.mcp_tools.sample_latency", return_value=(1, False)),
            mock.patch("app.main.random.uniform", return_value=0),
            self.assertLogs(mcp_tools.logger, level="WARNING"),
        ):
            async with agent:
                response = await agent.post(
                    "/benchmark/matrix",
                    json={
                        "runs": 1,
                        "requests_per_run": 1,
                        "concurrency": 1,
                        "seed": 1,
                    },
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["request_rows"]), 9)
        self.assertTrue(
            all(not row["trace_propagated"] for row in response.json()["request_rows"])
        )

    async def test_missing_adc_then_forbidden_still_falls_back(self) -> None:
        async def reject(request: httpx.Request) -> httpx.Response:
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(403, request=request)

        real_client = httpx.AsyncClient
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch(
                "google.oauth2.id_token.fetch_id_token",
                side_effect=DefaultCredentialsError("no ADC"),
            ),
            mock.patch(
                "app.mcp_tools.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(reject), **kwargs
                ),
            ),
            self.assertLogs(mcp_tools.logger, level="WARNING") as warnings,
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
        ):
            result, _ = await mcp_tools.RemoteHttpMCPClient(
                "https://service.run.app"
            ).run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={},
            )
        self.assertTrue(result["mcp_fallback"])
        self.assertTrue(any("Unable to obtain" in msg for msg in warnings.output))
        self.assertTrue(any("HTTP 403" in msg for msg in warnings.output))


class MCPAuthForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.real_client = httpx.AsyncClient
        self.agent = self.real_client(
            transport=httpx.ASGITransport(app=agent_app), base_url="http://agent"
        )
        self.requests: list[tuple[str | None, dict]] = []
        self.active = 0
        self.max_active = 0

    async def asyncTearDown(self) -> None:
        await self.agent.aclose()

    async def _remote(self, request: httpx.Request) -> httpx.Response:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0)
            payload = json.loads(request.content)
            authorization = request.headers.get("authorization")
            self.requests.append((authorization, payload))
            if authorization not in {
                "Bearer incoming.token",
                "Bearer explicit.token",
                "Bearer env.token",
                "Bearer adc.token",
                "Bearer matrix.token",
                "Bearer scaling.token",
                "Bearer concurrent1.token",
                "Bearer concurrent2.token",
            }:
                return httpx.Response(403, request=request)
            return await httpx.ASGITransport(app=mcp_app).handle_async_request(request)
        finally:
            self.active -= 1

    def _client(self, **kwargs: object) -> httpx.AsyncClient:
        if "transport" in kwargs:
            return self.real_client(**kwargs)
        return self.real_client(transport=httpx.MockTransport(self._remote), **kwargs)

    async def test_forwarded_authorization_and_explicit_token_take_priority(
        self,
    ) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {
                    "MCP_MODE": "remote",
                    "MCP_SERVER_URL": "https://mcp.example",
                    "MCP_AUTH_TOKEN": "env.token",
                },
                clear=True,
            ),
            mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
            mock.patch("google.oauth2.id_token.fetch_id_token") as fetch,
            self.assertLogs(telemetry.mcp_logger, level="INFO") as logs,
        ):
            for headers, expected in (
                ({"Authorization": "Bearer incoming.token"}, "Bearer incoming.token"),
                (
                    {
                        "Authorization": "Bearer incoming.token",
                        "X-MCP-Auth-Token": "explicit.token",
                    },
                    "Bearer explicit.token",
                ),
                (
                    {"X-MCP-Auth-Token": "Bearer explicit.token"},
                    "Bearer explicit.token",
                ),
            ):
                with self.subTest(headers=headers):
                    self.requests.clear()
                    response = await self.agent.post(
                        "/agentes/agent-payments-0001/invoke",
                        headers={**headers, "traceparent": TRACEPARENT},
                        json={"prompt": "invoice"},
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    debug = response.json()["telemetry_debug"]
                    self.assertTrue(debug["correlated"])
                    for tool in response.json()["tools_executed"]:
                        self.assertFalse(tool["mcp_fallback"])
                        self.assertEqual(tool["mcp_trace_id"], debug["agent_trace_id"])
                    self.assertTrue(self.requests)
                    self.assertTrue(all(auth == expected for auth, _ in self.requests))
                    self.assertTrue(
                        all(
                            "incoming.token" not in json.dumps(body)
                            and "explicit.token" not in json.dumps(body)
                            for _, body in self.requests
                        )
                    )
                    self.assertNotIn("incoming.token", response.text)
                    self.assertNotIn("explicit.token", response.text)
            fetch.assert_not_called()
        self.assertNotIn("incoming.token", "\n".join(logs.output))
        self.assertNotIn("explicit.token", "\n".join(logs.output))

    async def test_disabled_forwarding_uses_environment_or_adc_token(self) -> None:
        env = {
            "MCP_MODE": "remote",
            "MCP_SERVER_URL": "https://mcp.example",
            "MCP_FORWARD_AUTH": "false",
            "MCP_AUTH_TOKEN": "env.token",
        }
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
            mock.patch(
                "google.oauth2.id_token.fetch_id_token", return_value="adc.token"
            ) as fetch,
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
        ):
            for configured, expected in (
                ("env.token", "Bearer env.token"),
                ("", "Bearer adc.token"),
            ):
                self.requests.clear()
                os.environ["MCP_AUTH_TOKEN"] = configured
                response = await self.agent.post(
                    "/agentes/agent-payments-0001/invoke",
                    headers={
                        "Authorization": "Bearer incoming.token",
                        "X-MCP-Auth-Token": "explicit.token",
                        "traceparent": TRACEPARENT,
                    },
                    json={"prompt": "invoice"},
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(self.requests)
                self.assertTrue(all(auth == expected for auth, _ in self.requests))
                self.assertTrue(response.json()["telemetry_debug"]["correlated"])
            self.assertEqual(fetch.call_args.args[1], "https://mcp.example")

    async def test_benchmarks_forward_request_token_without_exposing_it(self) -> None:
        sample = SyntheticPrompt(domain="payments", prompt="invoice", expected_pii={})
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {
                    "MCP_MODE": "remote",
                    "MCP_SERVER_URL": "https://mcp.example",
                    "DATASET_DIR": tmp,
                },
                clear=True,
            ),
            mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
            mock.patch(
                "app.benchmark_runner._make_traffic",
                return_value=([sample] * 3, ["agent-payments-0001"] * 3),
            ),
            mock.patch("app.mcp_tools.sample_latency", return_value=(1, False)),
            mock.patch("app.main.random.uniform", return_value=0),
            mock.patch("app.telemetry.emit_log", wraps=telemetry.emit_log) as emitted,
        ):
            for path, headers, payload, expected in (
                (
                    "/benchmark/matrix",
                    {"Authorization": "Bearer matrix.token"},
                    {"runs": 1, "requests_per_run": 3, "concurrency": 3},
                    "Bearer matrix.token",
                ),
                (
                    "/benchmark/scaling",
                    {
                        "Authorization": "Bearer incoming.token",
                        "X-MCP-Auth-Token": "scaling.token",
                    },
                    {"agent_counts": [5], "concurrencies": [3]},
                    "Bearer scaling.token",
                ),
            ):
                with self.subTest(path=path):
                    self.requests.clear()
                    self.max_active = 0
                    response = await self.agent.post(
                        path, headers=headers, json=payload
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertTrue(self.requests)
                    self.assertGreaterEqual(len(self.requests), 3 * 9 * 2)
                    self.assertGreaterEqual(self.max_active, 2)
                    self.assertTrue(all(auth == expected for auth, _ in self.requests))
                    rows = response.json()["request_rows"]
                    self.assertTrue(any(row["trace_propagated"] for row in rows))
                    summaries = response.json()["summary_rows"]
                    for strategy, expected_pct in (
                        ("w3c_full_otel", 100.0),
                        ("partial_otel", 0.0),
                        ("broken_otel", 0.0),
                    ):
                        summary = next(
                            row
                            for row in summaries
                            if row["combination_id"] == f"hybrid_log_views+{strategy}"
                        )
                        self.assertEqual(summary["e2e_correlation_pct"], expected_pct)
                    self.assertNotIn("matrix.token", response.text)
                    self.assertNotIn("scaling.token", response.text)
                    self.assertTrue(
                        all(
                            "token" not in json.dumps(body) for _, body in self.requests
                        )
                    )
            log_contents = " ".join(
                str(call.args[0]) for call in emitted.call_args_list
            )
            self.assertNotIn("matrix.token", log_contents)
            self.assertNotIn("scaling.token", log_contents)

    async def test_concurrent_requests_keep_tokens_isolated(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"MCP_MODE": "remote", "MCP_SERVER_URL": "https://mcp.example"},
                clear=True,
            ),
            mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
        ):
            responses = await asyncio.gather(
                *(
                    self.agent.post(
                        "/agentes/agent-payments-0001/invoke",
                        headers={
                            "Authorization": f"Bearer concurrent{index}.token",
                            "traceparent": TRACEPARENT,
                        },
                        json={"prompt": f"invoice-{index}"},
                    )
                    for index in (1, 2)
                )
            )
        self.assertTrue(all(response.status_code == 200 for response in responses))
        self.assertEqual(len(self.requests), 4)
        self.assertTrue(
            all(
                auth
                == f"Bearer concurrent{body['params']['arguments']['prompt'][-1]}.token"
                for auth, body in self.requests
            )
        )

    async def test_forwarded_token_is_never_sent_over_http(self) -> None:
        with (
            mock.patch.dict(os.environ, {"MCP_FORWARD_AUTH": "true"}, clear=True),
            mock.patch("app.mcp_tools.httpx.AsyncClient") as client,
            self.assertRaisesRegex(ValueError, "HTTPS"),
        ):
            await mcp_tools.RemoteHttpMCPClient("http://mcp").run_tool(
                "billing_lookup",
                profile=AGENTS["agent-payments-0001"],
                prompt="invoice",
                headers={"Authorization": "Bearer incoming.token"},
            )
        client.assert_not_called()

    async def test_invalid_explicit_token_is_rejected(self) -> None:
        with mock.patch.dict(os.environ, {"MCP_FORWARD_AUTH": "true"}, clear=True):
            response = await self.agent.post(
                "/agentes/agent-payments-0001/invoke",
                headers={"X-MCP-Auth-Token": "bad token"},
                json={"prompt": "invoice"},
            )
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("bad token", response.text)

    async def test_context_token_reaches_direct_mcp_calls_and_is_reset(self) -> None:
        reset = auth_context.set_forwarded_auth_token("bEaReR incoming.token")
        try:
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
                self.assertLogs(telemetry.mcp_logger, level="INFO"),
            ):
                result, _ = await mcp_tools.RemoteHttpMCPClient(
                    "https://mcp.example"
                ).run_tool(
                    "billing_lookup",
                    profile=AGENTS["agent-payments-0001"],
                    prompt="invoice",
                    headers={},
                )
            self.assertFalse(result["mcp_fallback"])
            self.assertEqual(self.requests[0][0], "Bearer incoming.token")
        finally:
            auth_context.reset_forwarded_auth_token(reset)
        self.assertIsNone(auth_context.get_forwarded_auth_token())

    async def test_missing_header_does_not_inherit_ambient_token(self) -> None:
        reset = auth_context.set_forwarded_auth_token("incoming.token")
        try:
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "MCP_MODE": "remote",
                        "MCP_SERVER_URL": "https://mcp.example",
                        "MCP_AUTH_TOKEN": "env.token",
                    },
                    clear=True,
                ),
                mock.patch("app.mcp_tools.httpx.AsyncClient", side_effect=self._client),
                self.assertLogs(telemetry.mcp_logger, level="INFO"),
            ):
                response = await self.agent.post(
                    "/agentes/agent-payments-0001/invoke",
                    json={"prompt": "invoice"},
                )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(self.requests)
            self.assertTrue(
                all(auth == "Bearer env.token" for auth, _ in self.requests)
            )
            self.assertEqual(auth_context.get_forwarded_auth_token(), "incoming.token")
        finally:
            auth_context.reset_forwarded_auth_token(reset)

    async def test_middleware_restores_context_after_exception(self) -> None:
        from starlette.requests import Request

        from app.main import propagate_auth_token_middleware

        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/",
                "headers": [(b"authorization", b"Bearer explicit.token")],
            }
        )

        async def fail(_request: Request) -> NoReturn:
            self.assertEqual(auth_context.get_forwarded_auth_token(), "explicit.token")
            raise RuntimeError("failure")

        reset = auth_context.set_forwarded_auth_token("incoming.token")
        try:
            with self.assertRaisesRegex(RuntimeError, "failure"):
                await propagate_auth_token_middleware(request, fail)
            self.assertEqual(auth_context.get_forwarded_auth_token(), "incoming.token")
        finally:
            auth_context.reset_forwarded_auth_token(reset)
