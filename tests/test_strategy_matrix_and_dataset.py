import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import (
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
            with mock.patch.object(benchmark_runner, "DATASET_DIR", Path(tmp)):
                async with client:
                    response = await client.post(
                        "/benchmark/matrix", json={"runs": 1, "requests_per_run": 5}
                    )
                    default = await client.post("/benchmark/matrix", json={"runs": 0})
            self.assertTrue((Path(tmp) / "summary_dataset.csv").exists())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["ranking"]), 9)
        self.assertEqual(default.status_code, 422)
