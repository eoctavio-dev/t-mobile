import asyncio
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import (
    agents,
    benchmark_runner,
    dataset_exporter,
    mcp_tools,
    metrics,
    strategies,
    telemetry,
)
from app.agent_engine import DeterministicModelAdapter, UnauthorizedToolError
from app.agents import AGENTS
from app.main import app
from app.model import AgentProfile
from app.synthetic_generator import SyntheticPrompt

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
INCOMING = "4bf92f3577b34da6a3ce929d0e0e4736"


class MatrixInvocationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        metrics.configure()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def invoke(self, logging_name: str, otel_name: str) -> httpx.Response:
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            return await self.client.post(
                "/agentes/agent-payments-0001/invoke",
                json={"prompt": "refund for invoice 1"},
                headers={
                    "X-Logging-Strategy": logging_name,
                    "X-Otel-Strategy": otel_name,
                    "traceparent": TRACEPARENT,
                },
            )

    async def test_cross_combinations_behave_as_designed(self) -> None:
        expectations = {
            ("centralized_sinks", "broken_otel"): (False, False),
            ("decentralized_sinks", "partial_otel"): (False, True),
            ("decentralized_sinks", "w3c_full_otel"): (True, True),
            ("hybrid_log_views", "w3c_full_otel"): (True, True),
        }
        for (logging_name, otel_name), (correlated, structured) in expectations.items():
            body = (await self.invoke(logging_name, otel_name)).json()
            debug = body["telemetry_debug"]
            self.assertEqual(debug["correlated"], correlated, (logging_name, otel_name))
            self.assertEqual(debug["structured_log"], structured)

    async def test_partial_otel_keeps_agent_trace_but_loses_tools(self) -> None:
        telemetry.span_exporter.clear()
        await self.invoke("hybrid_log_views", "partial_otel")
        spans = telemetry.span_exporter.get_finished_spans()
        agent = next(s for s in spans if s.name == "agent.invoke")
        tools = [s for s in spans if s.name.startswith("mcp.tool.")]
        self.assertEqual(format(agent.context.trace_id, "032x"), INCOMING)
        self.assertTrue(
            all(format(s.context.trace_id, "032x") != INCOMING for s in tools)
        )
        loss = metrics.summary()["hybrid_log_views+partial_otel"]["telemetry_loss"]
        self.assertEqual(loss["broken_trace_context"], 1)

    async def test_broken_otel_emits_text_payload_without_correlation(self) -> None:
        with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
            await self.client.post(
                "/agentes/agent-support-0001/invoke",
                json={"prompt": "hi"},
                headers={"X-Otel-Strategy": "broken_otel", "traceparent": TRACEPARENT},
            )
        for record in captured.records:
            payload = json.loads(record.getMessage())
            self.assertIn("textPayload", payload)
            self.assertNotIn("logging.googleapis.com/trace", payload)

    async def test_legacy_header_maps_and_unknown_strategy_is_400(self) -> None:
        combo = strategies.resolve("centralized")
        self.assertEqual(combo.combination_id, "centralized_sinks+w3c_full_otel")
        self.assertEqual(combo.label, "centralized")
        self.assertEqual(len(strategies.all_combination_ids()), 9)
        for headers in ({"X-Logging-Strategy": "x"}, {"X-Otel-Strategy": "x"}):
            response = await self.client.post(
                "/agentes/agent-cyber-0001/invoke",
                json={"prompt": "x"},
                headers=headers,
            )
            self.assertEqual(response.status_code, 400)


class AdapterAndLatencyTests(unittest.TestCase):
    def test_adapter_is_deterministic_and_respects_allowed_tools(self) -> None:
        adapter = DeterministicModelAdapter()
        payments = AGENTS["agent-payments-0001"]
        for _ in range(5):
            plan = adapter.plan(payments, "Customer disputes a charge on invoice")
            self.assertEqual(plan.selected_tool, "billing_lookup")
        self.assertEqual(adapter.select_tool(payments, "possible fraud"), "fraud_score")
        # La regla de red no aplica a un agente sin esa herramienta: usa el fallback.
        support = AGENTS["agent-support-0001"]
        self.assertEqual(adapter.select_tool(support, "packet loss"), "ticket_search")
        self.assertEqual(
            [c.tool_name for c in adapter.plan(payments, "x").commands],
            payments.allowed_tools,
        )

    def test_agent_without_tools_is_rejected(self) -> None:
        profile = AgentProfile(
            agent_id="a", team_id="t", project_id="p", model_provider="m",
            base_latency_ms=1, allowed_tools=[],
        )  # fmt: skip
        with self.assertRaises(UnauthorizedToolError):
            DeterministicModelAdapter().plan(profile, "hi")

    def test_spike_multiplies_latency(self) -> None:
        profile = mcp_tools.TOOL_LATENCY["fraud_score"]
        with (
            mock.patch("app.mcp_tools.random.uniform", return_value=0.0),
            mock.patch("app.mcp_tools.random.random", return_value=0.0),
        ):
            latency, spike = mcp_tools.sample_latency("fraud_score")
        self.assertTrue(spike)
        self.assertEqual(latency, profile.base_ms * profile.spike_multiplier)
        with (
            mock.patch("app.mcp_tools.random.uniform", return_value=0.0),
            mock.patch("app.mcp_tools.random.random", return_value=0.99),
        ):
            latency, spike = mcp_tools.sample_latency("fraud_score")
        self.assertFalse(spike)
        self.assertEqual(latency, profile.base_ms)


class DatasetTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_uses_active_span_and_requires_matching_remote_trace(
        self,
    ) -> None:
        from opentelemetry import trace

        mismatch = ""

        async def handler(request: httpx.Request) -> httpx.Response:
            incoming = request.headers["traceparent"].split("-")[1]
            active = trace.get_current_span().get_span_context()
            self.assertTrue(active.is_valid)
            self.assertEqual(format(active.trace_id, "032x"), incoming)
            tool_trace = "a" * 32 if mismatch == "mcp" else incoming
            return httpx.Response(
                200,
                json={
                    "tools_executed": [
                        {
                            "trace_id": incoming,
                            "mcp_trace_id": tool_trace,
                            "mcp_fallback": False,
                            "had_spike": False,
                        }
                    ],
                    "telemetry_debug": {
                        "incoming_trace_id": "b" * 32
                        if mismatch == "incoming"
                        else incoming,
                        "agent_trace_id": "c" * 32 if mismatch == "agent" else incoming,
                        "structured_log": True,
                    },
                },
            )

        sample = SyntheticPrompt(domain="payments", prompt="invoice", expected_pii={})
        with mock.patch.dict(os.environ, {"MCP_MODE": "remote"}):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="http://testserver"
            ) as client:
                for mismatch in ("", "incoming", "agent", "mcp"):
                    row = await benchmark_runner._send(
                        client,
                        asyncio.Semaphore(1),
                        sample,
                        "agent-payments-0001",
                        1,
                        "hybrid_log_views+w3c_full_otel",
                    )
                    self.assertEqual(row["trace_propagated"], mismatch == "")

    async def test_matrix_exports_datasets_and_hybrid_full_leads(self) -> None:
        config = benchmark_runner.MatrixConfig(runs=2, requests_per_run=20, seed=7)
        with tempfile.TemporaryDirectory() as tmp:
            result = await benchmark_runner.run_matrix(app, config, Path(tmp))
            with (Path(tmp) / "requests_dataset.csv").open(newline="") as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, dataset_exporter.REQUEST_COLUMNS)
                requests = list(reader)
            with (Path(tmp) / "summary_dataset.csv").open(newline="") as handle:
                reader = csv.DictReader(handle)
                self.assertEqual(reader.fieldnames, dataset_exporter.SUMMARY_COLUMNS)
                summaries = list(reader)
            jsonl = (Path(tmp) / "requests_dataset.jsonl").read_text().splitlines()

        self.assertEqual(len(requests), 2 * 9 * 20)
        self.assertEqual(len(jsonl), len(requests))
        self.assertEqual(len(summaries), 2 * 9)
        self.assertEqual(
            result["recommended_combination"], "hybrid_log_views+w3c_full_otel"
        )
        leader = result["ranking"][0]
        self.assertEqual(leader["e2e_correlation_pct"], 100.0)
        self.assertEqual(leader["pii_leak_pct"], 0.0)
        self.assertEqual(leader["success_rate_pct"], 100.0)
        self.assertEqual([r["rank"] for r in result["ranking"]], list(range(1, 10)))
        self.assertTrue(all(r["pii_leaked"] == "False" for r in requests))

    def test_percentile_and_pct_helpers(self) -> None:
        self.assertEqual(benchmark_runner.percentile([], 0.5), 0.0)
        self.assertEqual(benchmark_runner.percentile([10, 20, 30], 0.5), 20)
        self.assertEqual(benchmark_runner.percentile([10, 20], 1.0), 20)
        self.assertEqual(benchmark_runner.pct(1, 0), 0.0)

    async def test_matrix_endpoint_returns_ranking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            )
            with mock.patch.dict(os.environ, {"DATASET_DIR": tmp}):
                async with client:
                    response = await client.post(
                        "/benchmark/matrix", json={"runs": 1, "requests_per_run": 5}
                    )
                    default = await client.post("/benchmark/matrix", json={"runs": 0})
            self.assertTrue((Path(tmp) / "summary_dataset.csv").exists())
            request_rows = [
                json.loads(line)
                for line in (Path(tmp) / "requests_dataset.jsonl")
                .read_text()
                .splitlines()
            ]
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["ranking"]), 9)
        self.assertEqual(body["request_rows"], request_rows)
        self.assertEqual(len(body["summary_rows"]), 9)
        self.assertEqual(default.status_code, 422)

    def test_dataset_default_and_override(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(dataset_exporter._output_dir(None), Path("/tmp/datasets"))
        with mock.patch.dict(os.environ, {"DATASET_DIR": "/tmp/custom"}):
            self.assertEqual(dataset_exporter._output_dir(None), Path("/tmp/custom"))
            self.assertEqual(
                dataset_exporter._output_dir(Path("/tmp/explicit")),
                Path("/tmp/explicit"),
            )


class ScalingAndHopsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        metrics.configure()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        strategies.reset_quotas()
        agents.unregister_virtual()

    async def test_central_dlp_runs_after_formatting_and_breaks_correlation(
        self,
    ) -> None:
        with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
            response = await self.client.post(
                "/agentes/agent-support-0001/invoke",
                json={"prompt": "hi"},
                headers={
                    "X-Logging-Strategy": "centralized_sinks",
                    "X-Otel-Strategy": "w3c_full_otel",
                    "traceparent": TRACEPARENT,
                },
            )
        self.assertFalse(response.json()["telemetry_debug"]["structured_log"])
        for record in captured.records:
            payload = json.loads(record.getMessage())
            self.assertIn("textPayload", payload)
            self.assertNotIn("logging.googleapis.com/trace", payload)

    async def test_hops_join_the_w3c_chain_only_when_propagated(self) -> None:
        for otel_name, expected in (("w3c_full_otel", True), ("broken_otel", False)):
            telemetry.span_exporter.clear()
            with self.assertLogs(telemetry.mcp_logger, level="INFO"):
                await self.client.post(
                    "/agentes/agent-support-0001/invoke",
                    json={"prompt": "hi"},
                    headers={"X-Otel-Strategy": otel_name, "traceparent": TRACEPARENT},
                )
            spans = {s.name: s for s in telemetry.span_exporter.get_finished_spans()}
            for name in ("gateway.route", "model_armor.screen"):
                self.assertEqual(
                    format(spans[name].context.trace_id, "032x") == INCOMING, expected
                )

    async def test_sink_quota_per_agent_returns_507(self) -> None:
        strategies.apply_quotas(strategies.Quotas(sink_agent_quota=1))
        codes = []
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            for agent_id in ("agent-support-0001", "agent-cyber-0001"):
                response = await self.client.post(
                    f"/agentes/{agent_id}/invoke",
                    json={"prompt": "hi"},
                    headers={"X-Logging-Strategy": "decentralized_sinks"},
                )
                codes.append(response.status_code)
        self.assertEqual(codes, [200, 507])

    async def test_dlp_queue_overflow_returns_429(self) -> None:
        strategies.apply_quotas(
            strategies.Quotas(dlp_slots=1, dlp_queue_limit=0, dlp_service_ms=30)
        )
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            responses = await asyncio.gather(
                *(
                    self.client.post(
                        "/agentes/agent-support-0001/invoke",
                        json={"prompt": "hi"},
                        headers={"X-Logging-Strategy": "centralized_sinks"},
                    )
                    for _ in range(6)
                )
            )
        self.assertIn(429, {r.status_code for r in responses})

    async def test_tool_metrics_are_reported_per_pattern(self) -> None:
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            await self.client.post(
                "/agentes/agent-support-0001/invoke", json={"prompt": "hi"}
            )
        tools = metrics.summary()["hybrid_otel"]["tools"]
        self.assertTrue(tools)
        self.assertTrue(all(t["calls"] >= 1 and "p95_ms" in t for t in tools.values()))

    async def test_virtual_agents_are_registered_and_removed(self) -> None:
        agents.register_virtual(50)
        self.assertEqual(len(AGENTS), 50)
        agents.unregister_virtual()
        self.assertEqual(len(AGENTS), 5)

    async def test_scaling_endpoint_exports_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"DATASET_DIR": tmp}):
                response = await self.client.post(
                    "/benchmark/scaling",
                    json={"agent_counts": [10], "concurrencies": [5], "seed": 1},
                )
                bad = await self.client.post(
                    "/benchmark/scaling", json={"agent_counts": [0]}
                )
            self.assertTrue((Path(tmp) / "scaling_dataset.csv").exists())
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body["rows"]), 9)
        self.assertEqual(body["summary_rows"], body["rows"])
        self.assertEqual(len(body["request_rows"]), 9 * 40)
        self.assertTrue(
            all(
                row["agents"] == 10 and row["concurrency"] == 5
                for row in body["request_rows"]
            )
        )
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(len(AGENTS), 5)
