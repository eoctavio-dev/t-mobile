import asyncio
import json
import unittest

import httpx

from app import dlp, metrics, strategies, telemetry
from app.agents import AGENTS
from app.main import app
from app.synthetic_generator import SyntheticPromptFactory

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
ITERATIONS = 10


def agent_for(domain: str) -> str:
    return next(a.agent_id for a in AGENTS.values() if a.team_id == f"team-{domain}")


class ClientTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        metrics.configure()
        for strategy in strategies.LOGGING_STRATEGIES.values():
            strategy.active = 0
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()


class SyntheticGeneratorTests(ClientTestCase):
    def test_each_domain_yields_prompt_with_all_pii(self) -> None:
        factory = SyntheticPromptFactory(seed=7)
        self.assertEqual(
            sorted(factory.domains), ["cyber", "network", "payments", "support"]
        )
        for domain in factory.domains:
            sample = factory.create(domain)
            self.assertEqual(sample.domain, domain)
            self.assertEqual(sorted(sample.expected_pii), ["email", "phone", "ssn"])
            for value in sample.expected_pii.values():
                self.assertIn(value, sample.prompt)

    def test_unknown_domain_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SyntheticPromptFactory().create("billing")

    async def test_no_pii_leaks_into_logs_across_random_iterations(self) -> None:
        factory = SyntheticPromptFactory()
        for domain in factory.domains:
            for _ in range(ITERATIONS):
                sample = factory.create(domain)
                with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
                    response = await self.client.post(
                        f"/agentes/{agent_for(domain)}/invoke",
                        json={"prompt": sample.prompt},
                    )
                self.assertEqual(response.status_code, 200)
                emitted = [r.getMessage() for r in captured.records]
                emitted.append(json.dumps(response.json()["telemetry_debug"]))
                for kind, value in sample.expected_pii.items():
                    for line in emitted:
                        self.assertNotIn(value, line, f"{kind} leaked ({domain})")

    def test_mask_pii_covers_phone_formats_but_not_trace_ids(self) -> None:
        for phone in ("555-123-4567", "(555)123-4567", "555.123.4567", "+1-555-123-4567",
                      "001-555-123-4567x123"):  # fmt: skip
            self.assertEqual(
                dlp.mask_pii(f"call {phone} now"), "call [REDACTED_PHONE] now"
            )
        span_id = "a16ee9669271136e"
        self.assertEqual(dlp.mask_pii(span_id), span_id)


class MetricsTests(ClientTestCase):
    def test_percentile_edge_cases(self) -> None:
        self.assertEqual(metrics.percentile([10, 20], [0, 0, 0], 0.5), 0.0)
        self.assertEqual(metrics.percentile([10, 20], [0, 0, 4], 0.5), 20.0)

    async def test_summary_reports_percentiles_errors_and_loss(self) -> None:
        for duration in (10, 20, 30, 40, 60, 80, 90, 110, 140, 480):
            metrics.record_request(
                team_id="team-x",
                arch_pattern="hybrid_otel",
                http_status=200,
                duration_ms=duration,
            )
        metrics.record_request(
            team_id="team-x",
            arch_pattern="hybrid_otel",
            http_status=429,
            duration_ms=1,
        )
        metrics.record_loss(
            team_id="team-x", arch_pattern="hybrid_otel", reason="unstructured_log"
        )
        metrics.inflight("hybrid_otel", 2)

        body = (await self.client.get("/metrics/summary")).json()["hybrid_otel"]
        self.assertEqual(body["total_requests"], 11)
        self.assertEqual(body["errors"], 1)
        self.assertEqual(body["loss_total"], 1)
        self.assertEqual(body["telemetry_loss"]["unstructured_log"], 1)
        self.assertEqual(body["inflight"], 2)
        self.assertLessEqual(body["p50_ms"], body["p95_ms"])
        self.assertLessEqual(body["p95_ms"], body["p99_ms"])
        self.assertGreater(body["p99_ms"], 400)
        self.assertLess(body["p50_ms"], 100)

    async def test_invocation_is_recorded_without_high_cardinality_labels(
        self,
    ) -> None:
        agent_id = agent_for("network")
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            await self.client.post(
                f"/agentes/{agent_id}/invoke",
                json={"prompt": "hi", "test_request_id": "abc"},
            )
        body = (await self.client.get("/metrics/summary")).json()["hybrid_otel"]
        self.assertEqual(body["total_requests"], 1)
        self.assertEqual(body["inflight"], 0)
        data = metrics.reader.get_metrics_data()
        for rm in data.resource_metrics:
            for sm in rm.scope_metrics:
                for metric in sm.metrics:
                    for point in metric.data.data_points:
                        self.assertNotIn("agent_id", point.attributes)
                        self.assertNotIn("test_request_id", point.attributes)


class StrategyTests(ClientTestCase):
    async def burst(self, pattern: str | None, count: int = 20) -> list[httpx.Response]:
        headers = {"traceparent": TRACEPARENT}
        if pattern:
            headers["X-Arch-Pattern"] = pattern
        with self.assertLogs(telemetry.mcp_logger, level="INFO"):
            return await asyncio.gather(
                *(
                    self.client.post(
                        f"/agentes/{agent_for('network')}/invoke",
                        json={"prompt": "load"},
                        headers=headers,
                    )
                    for _ in range(count)
                )
            )

    async def test_centralized_saturates_with_429_and_507(self) -> None:
        statuses = {r.status_code for r in await self.burst("centralized")}
        self.assertEqual(statuses, {200, 429, 507})
        summary = (await self.client.get("/metrics/summary")).json()["centralized"]
        self.assertEqual(summary["errors"], 12)
        self.assertEqual(summary["total_requests"], 20)

    async def test_broken_otel_loses_context_logs_and_hits_sink_limit(self) -> None:
        responses = await self.burst("broken_otel")
        statuses = {r.status_code for r in responses}
        self.assertEqual(statuses, {200, 507})
        ok = [r.json() for r in responses if r.status_code == 200]
        self.assertTrue(all(not b["telemetry_debug"]["correlated"] for b in ok))
        loss = (await self.client.get("/metrics/summary")).json()["broken_otel"][
            "telemetry_loss"
        ]
        self.assertEqual(loss["broken_trace_context"], len(ok))
        self.assertEqual(loss["unstructured_log"], len(ok))

    async def test_hybrid_is_default_and_never_rejects_or_loses_telemetry(
        self,
    ) -> None:
        responses = await self.burst(None)
        self.assertEqual({r.status_code for r in responses}, {200})
        self.assertTrue(
            all(r.json()["telemetry_debug"]["correlated"] for r in responses)
        )
        summary = (await self.client.get("/metrics/summary")).json()["hybrid_otel"]
        self.assertEqual(summary["loss_total"], 0)
        self.assertEqual(summary["errors"], 0)

    async def test_unknown_pattern_returns_400(self) -> None:
        response = await self.client.post(
            f"/agentes/{agent_for('cyber')}/invoke",
            json={"prompt": "x"},
            headers={"X-Arch-Pattern": "nope"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(strategies.resolve("nope"))

    async def test_failure_is_counted_as_500_and_releases_capacity(self) -> None:
        from unittest import mock

        with (
            mock.patch("app.main.mcp_tools.run_tool", side_effect=RuntimeError("x")),
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
            self.assertRaises(RuntimeError),
        ):
            await self.client.post(
                f"/agentes/{agent_for('cyber')}/invoke", json={"prompt": "x"}
            )
        self.assertEqual(strategies.LOGGING_STRATEGIES["hybrid_log_views"].active, 0)
        summary = metrics.summary()["hybrid_otel"]
        self.assertEqual((summary["total_requests"], summary["errors"]), (1, 1))
        self.assertEqual(summary["inflight"], 0)
