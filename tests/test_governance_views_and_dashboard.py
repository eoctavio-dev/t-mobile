import json
import os
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import dlp, governance_views, telemetry
from app.main import app

ROOT = Path(__file__).resolve().parent.parent


class GovernanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        with governance_views._lock:
            governance_views._events.clear()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_team_view_filters_and_masks_events(self) -> None:
        with (
            mock.patch.dict(os.environ, {"TELEMETRY_BACKEND": "memory"}),
            mock.patch("app.main.random.uniform", return_value=0),
            mock.patch("app.mcp_tools.sample_latency", return_value=(1, False)),
            self.assertLogs(telemetry.mcp_logger, level="INFO"),
        ):
            for domain in ("payments", "cyber"):
                response = await self.client.post(
                    f"/agentes/agent-{domain}-0001/invoke",
                    headers={
                        "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
                    },
                    json={"prompt": "invoice jane@example.com 4111 1111 1111 1111"},
                )
                self.assertEqual(response.status_code, 200)
            payments = await self.client.get("/governance/team-view/team-payments")
            cyber = await self.client.get("/governance/team-view/team-cyber")
            unknown = await self.client.get("/governance/team-view/team-other")
        for response, team in ((payments, "team-payments"), (cyber, "team-cyber")):
            body = response.json()
            self.assertEqual(response.status_code, 200)
            self.assertGreater(body["total_events"], 0)
            self.assertGreater(body["correlated_events"], 0)
            self.assertEqual(body["pii_leaks_detected"], 0)
            self.assertTrue(
                all(record["team_id"] == team for record in body["records"])
            )
            self.assertIn(team, body["cloud_logging_filter"])
            self.assertIn("_Default._AllLogs", body["log_analytics_sql"])
            self.assertNotIn("jane@example.com", response.text)
            self.assertNotIn("4111 1111 1111 1111", response.text)
        self.assertEqual(unknown.status_code, 404)

    async def test_cloud_logging_filters_and_sanitizes_untrusted_records(self) -> None:
        response = mock.Mock()
        response.json.return_value = {
            "entries": [
                {
                    "jsonPayload": {
                        "team_id": "team-payments",
                        "message": "jane@example.com Bearer private.token",
                        "nested": {"authorization": "private-token"},
                    }
                },
                {"jsonPayload": {"team_id": "team-cyber", "message": "other team"}},
            ],
            "nextPageToken": "more",
        }
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with (
            mock.patch.dict(
                os.environ, {"TELEMETRY_BACKEND": "gcp", "GCP_PROJECT_ID": "lab"}
            ),
            mock.patch(
                "app.governance_views.google.auth.default",
                return_value=(object(), "lab"),
            ),
            mock.patch("app.governance_views.AuthorizedSession", return_value=session),
        ):
            result = await self.client.get("/governance/team-view/team-payments")
        self.assertEqual(result.status_code, 200)
        body = result.json()
        self.assertEqual(body["total_events"], 1)
        self.assertEqual(body["pii_leaks_detected"], 1)
        self.assertTrue(body["truncated"])
        self.assertNotIn("jane@example.com", result.text)
        self.assertNotIn("private.token", result.text)
        self.assertNotIn("private-token", result.text)
        query = session.post.call_args.kwargs["json"]
        self.assertIn("_Default/views/_AllLogs", query["resourceNames"][0])
        self.assertIn('jsonPayload.team_id="team-payments"', query["filter"])

    async def test_cloud_logging_failure_falls_back_to_memory(self) -> None:
        from google.auth.exceptions import DefaultCredentialsError
        from requests.exceptions import HTTPError

        governance_views.capture(
            {"team_id": "team-payments", "message": "jane@example.com"}
        )
        governance_views.capture({"team_id": "team-cyber", "message": "other team"})
        for stage, error in (
            ("auth", DefaultCredentialsError("unavailable")),
            ("status", HTTPError("403 Forbidden")),
            ("post", HTTPError("network error")),
            ("json", ValueError("invalid JSON")),
        ):
            session = mock.MagicMock()
            session.__enter__.return_value = session
            response = session.post.return_value
            if stage == "post":
                session.post.side_effect = error
            elif stage == "status":
                response.raise_for_status.side_effect = error
            elif stage == "json":
                response.json.side_effect = error
            with (
                self.subTest(stage=stage),
                mock.patch.dict(
                    os.environ, {"TELEMETRY_BACKEND": "gcp", "GCP_PROJECT_ID": "lab"}
                ),
                mock.patch(
                    "app.governance_views.google.auth.default",
                    return_value=(object(), "lab"),
                    side_effect=error if stage == "auth" else None,
                ),
                mock.patch(
                    "app.governance_views.AuthorizedSession", return_value=session
                ),
                self.assertLogs(governance_views.logger, level="WARNING") as logs,
            ):
                result = await self.client.get("/governance/team-view/team-payments")
            self.assertEqual(result.status_code, 200)
            body = result.json()
            self.assertEqual(body["source"], "instance_memory")
            self.assertEqual(body["total_events"], 1)
            self.assertEqual(body["records"][0]["team_id"], "team-payments")
            self.assertNotIn("jane@example.com", result.text)
            self.assertIn("Cloud Logging", logs.output[0])
            self.assertIn("instance_memory", logs.output[0])

    async def test_cloud_response_validates_payload_and_preserves_trace(self) -> None:
        trace = "projects/lab/traces/4bf92f3577b34da6a3ce929d0e0e4736"
        response = mock.Mock()
        response.json.return_value = {
            "entries": [
                None,
                {"jsonPayload": "not a record"},
                {
                    "trace": trace,
                    "spanId": "1234567890123456",
                    "jsonPayload": {
                        "team_id": "team-payments",
                        "event_type": "governance_request",
                        "correlated": True,
                        "nested": [{"id_token": "secret", "text": "a@example.com"}, 1],
                    },
                },
                {"trace": trace, "jsonPayload": {"team_id": "team-payments"}},
                {"jsonPayload": {"team_id": "team-cyber"}},
            ]
        }
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with (
            mock.patch.dict(
                os.environ, {"TELEMETRY_BACKEND": "gcp", "GCP_PROJECT_ID": "lab"}
            ),
            mock.patch(
                "app.governance_views.google.auth.default",
                return_value=(object(), "lab"),
            ),
            mock.patch("app.governance_views.AuthorizedSession", return_value=session),
        ):
            result = await self.client.get("/governance/team-view/team-payments")
            self.assertEqual(result.status_code, 200)
            body = result.json()
            self.assertEqual(body["total_events"], 2)
            self.assertEqual(body["correlated_events"], 2)
            self.assertFalse(body["truncated"])
            self.assertEqual(body["pii_leaks_detected"], 1)
            self.assertEqual(body["records"][0][dlp.TRACE_FIELD], trace)
            self.assertEqual(body["records"][0][dlp.SPAN_FIELD], "1234567890123456")
            self.assertNotIn("secret", result.text)
            self.assertNotIn("a@example.com", result.text)
            response.json.return_value = {"entries": "invalid"}
            with self.assertLogs(governance_views.logger, level="WARNING"):
                invalid = await self.client.get("/governance/team-view/team-payments")
            self.assertEqual(invalid.status_code, 200)
            self.assertEqual(invalid.json()["source"], "instance_memory")

    async def test_empty_and_truncated_memory_views_are_explicit(self) -> None:
        with mock.patch.dict(os.environ, {"TELEMETRY_BACKEND": "memory"}):
            empty = (
                await self.client.get("/governance/team-view/team-payments")
            ).json()
            self.assertEqual(empty["total_events"], 0)
            self.assertEqual(empty["correlation_rate_pct"], 0.0)
            self.assertFalse(empty["truncated"])
            for _ in range(1000):
                governance_views.capture({"team_id": "team-cyber", "message": "ok"})
            truncated = (
                await self.client.get("/governance/team-view/team-payments")
            ).json()
            self.assertTrue(truncated["truncated"])
            self.assertEqual(truncated["total_events"], 0)
            with mock.patch.dict(os.environ, {"GCP_PROJECT_ID": "bad project"}):
                invalid = await self.client.get("/governance/team-view/team-payments")
                self.assertEqual(invalid.status_code, 503)

    def test_gcp_emits_structured_metrics_and_health_events(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"TELEMETRY_BACKEND": "gcp", "OTEL_SERVICE_NAME": "mock-mcp-server"},
            ),
            self.assertLogs(governance_views.event_logger, level="INFO") as logs,
        ):
            governance_views.emit_health()
            governance_views.emit_request(
                team_id="team-payments",
                agent_id="agent-payments-0001",
                otel_strategy="partial_otel",
                trace_id="a" * 32,
                span_id="b" * 16,
                correlated=True,
                structured=False,
                redactions=2,
                tool_latencies=[("billing_lookup", 42.0)],
                mcp_fallback=False,
            )
        health, request, tool = [json.loads(line.getMessage()) for line in logs.records]
        self.assertEqual(health["service_name"], "mock-mcp-server")
        self.assertFalse(request["correlated"])
        self.assertNotIn(dlp.TRACE_FIELD, request)
        self.assertEqual(request["dlp_redactions"], 2)
        self.assertEqual(tool["mcp_latency_ms"], 42.0)
        self.assertEqual(tool["tool_name"], "billing_lookup")


class DashboardTests(unittest.TestCase):
    def test_dashboard_and_filters_match_governance_metrics(self) -> None:
        directory = ROOT / "infra" / "observability"
        dashboard = json.loads(
            (directory / "dashboard_agent_governance.json").read_text()
        )
        filters = json.loads((directory / "logging_filters.json").read_text())
        self.assertEqual(len(dashboard["mosaicLayout"]["tiles"]), 4)
        for team in ("payments", "network", "cyber", "support"):
            self.assertIn(f'team-{team}"', filters[f"team-{team}"])
            self.assertIn(
                f"= 'team-{team}'",
                (directory / "log_analytics_queries.sql").read_text(),
            )
        self.assertIn("agent_mcp_latency_ms", json.dumps(dashboard))
        self.assertIn("agent_e2e_correlated_requests", json.dumps(dashboard))
        self.assertIn("agent_container_health_checks", json.dumps(dashboard))

    def test_payment_card_redacted(self) -> None:
        self.assertEqual(
            dlp.mask_pii("card 4111 1111 1111 1111"), "card [REDACTED_CARD]"
        )
        self.assertEqual(dlp.count_pii("card 4111 1111 1111 1111"), 1)
