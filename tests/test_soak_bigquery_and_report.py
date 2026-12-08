import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import architecture_report, bigquery_sink, governance_views
from app.main import app
from scripts import soak_campaign


class SoakTests(unittest.IsolatedAsyncioTestCase):
    async def test_profiles_and_campaign_windows(self) -> None:
        steady = soak_campaign.plan("steady_enterprise", 0, 3)
        self.assertEqual(len(steady), 20)
        self.assertEqual(sum(case["prompt"] != "invoice" for case in steady), 3)
        self.assertEqual({case["team"] for case in steady}, set(soak_campaign.TEAMS))
        surge = soak_campaign.plan("traffic_surge_and_attack", 2, 4)
        self.assertGreater(
            len(surge), len(soak_campaign.plan("traffic_surge_and_attack", 0, 4))
        )
        self.assertEqual(
            {case["logging"] for case in surge},
            {"centralized_sinks", "hybrid_log_views"},
        )
        self.assertEqual(
            {case["mode"] for case in surge if case["prompt"] != "invoice"},
            {"enforce", "audit_only"},
        )
        self.assertEqual(
            [
                soak_campaign.plan("otel_drift_incident", i, 5)[0]["otel"]
                for i in range(5)
            ],
            [
                "w3c_full_otel",
                "partial_otel",
                "broken_otel",
                "w3c_full_otel",
                "w3c_full_otel",
            ],
        )

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/telemetry/flush-bigquery":
                return httpx.Response(
                    200, json={"status": "buffered_fallback", "rows_processed": 1}
                )
            trace = request.headers["traceparent"].split("-")[1]
            body = json.loads(request.content)
            if body["prompt"] != "invoice":
                return httpx.Response(403, json={"verdict": "BLOCKED"})
            return httpx.Response(
                200,
                json={
                    "verdict": "ALLOWED",
                    "telemetry_debug": {"correlated": True, "agent_trace_id": trace},
                    "tools_executed": [
                        {"trace_id": trace, "mcp_fallback": False, "had_spike": True}
                    ],
                },
            )

        original = httpx.AsyncClient
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                soak_campaign.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original(
                    transport=httpx.MockTransport(handler), **kw
                ),
            ),
        ):
            result = await soak_campaign.run_campaign(
                "http://localhost",
                "",
                "steady_enterprise",
                1,
                0.001,
                Path(tmp),
                windows=2,
            )
            saved = json.loads(Path(result["path"]).read_text())
        self.assertEqual(len(saved["windows"]), 2)
        self.assertEqual(saved["windows"][0]["blocked"], 3)
        self.assertEqual(saved["windows"][0]["correlation_rate_pct"], 100)
        self.assertEqual(saved["windows"][0]["mcp_spikes"], 17)

    async def test_invalid_configuration_and_http_error(self) -> None:
        with self.assertRaises(ValueError):
            soak_campaign.plan("bad", 0, 1)
        with self.assertRaises(ValueError):
            await soak_campaign.run_campaign(
                "http://localhost", "", "steady_enterprise", 0, 1, Path("/tmp")
            )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(500, json={})),
            base_url="http://localhost",
        ) as client:
            with self.assertRaisesRegex(ValueError, "HTTP 500"):
                await soak_campaign._send(
                    client, soak_campaign.plan("steady_enterprise", 0, 1)[0]
                )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(403, json={"detail": "IAM denied"})
            ),
            base_url="http://localhost",
        ) as client:
            with self.assertRaisesRegex(ValueError, "outside Model Armor"):
                await soak_campaign._send(
                    client, soak_campaign.plan("steady_enterprise", 0, 1)[0]
                )

    async def test_flush_endpoint_publishes_last_window(self) -> None:
        window = {
            "profile": "steady_enterprise",
            "window_index": 0,
            "requests": 20,
            "p95_ms": 10,
            "correlation_rate_pct": 100,
            "blocked": 3,
            "errors_429": 0,
            "errors_507": 0,
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ, {"DATASET_DIR": tmp, "TELEMETRY_BACKEND": "memory"}
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client:
                response = await client.post(
                    "/telemetry/flush-bigquery",
                    json={"campaign_id": "a" * 32, "windows": [window]},
                )
                await client.post(
                    "/telemetry/flush-bigquery",
                    json={"campaign_id": "a" * 32, "windows": [window]},
                )
                overview = await client.get("/governance/overview")
                report = await client.get("/reports/architecture-summary")
                files = list(Path(tmp).glob("soak_*_server_*.json"))
                stored = json.loads(files[0].read_text())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "buffered_fallback")
        self.assertEqual(overview.json()["latest_soak_window"], window)
        self.assertEqual(overview.json()["soak_windows"], [window])
        self.assertIn("Architecture benchmark report", report.json()["markdown"])
        self.assertIn("steady_enterprise", report.json()["markdown"])
        self.assertEqual(len(stored["windows"]), 1)


class SinkAndReportTests(unittest.TestCase):
    def setUp(self) -> None:
        with governance_views._lock:
            governance_views._export_events.clear()
            governance_views._sequence = 0
        bigquery_sink._cursor = 0

    def test_insert_and_fallback_are_incremental_and_do_not_export_prompts(
        self,
    ) -> None:
        governance_views.capture(
            {
                "team_id": "team-cyber",
                "event_type": "governance_request",
                "message": "person@example.com",
                "correlated": True,
            }
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ, {"DATASET_DIR": tmp, "TELEMETRY_BACKEND": "gcp"}
            ),
        ):
            with mock.patch("app.bigquery_sink._insert", return_value=[]) as insert:
                result = bigquery_sink.flush(bigquery_sink.FlushRequest())
            self.assertEqual(result["status"], "inserted")
            self.assertNotIn("person@example.com", json.dumps(insert.call_args.args[0]))
            self.assertEqual(
                bigquery_sink.flush(bigquery_sink.FlushRequest())["status"], "empty"
            )
            governance_views.capture(
                {
                    "team_id": "team-cyber",
                    "event_type": "model_armor_decision",
                    "verdict": "BLOCKED",
                }
            )
            with mock.patch(
                "app.bigquery_sink._insert",
                side_effect=bigquery_sink.GoogleAuthError("denied"),
            ):
                result = bigquery_sink.flush(bigquery_sink.FlushRequest())
            self.assertEqual(result["status"], "buffered_fallback")
            rows = [
                json.loads(line)
                for line in Path(result["buffer_path"]).read_text().splitlines()
            ]
            self.assertEqual(rows[0]["armor_verdict"], "BLOCKED")
            self.assertEqual(
                bigquery_sink.flush(bigquery_sink.FlushRequest())["status"], "empty"
            )

    def test_partial_insert_and_report(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ, {"DATASET_DIR": tmp, "TELEMETRY_BACKEND": "gcp"}
            ),
        ):
            for team in ("team-cyber", "team-payments"):
                governance_views.capture(
                    {"team_id": team, "event_type": "governance_request"}
                )
            with mock.patch("app.bigquery_sink._insert", return_value=[1]):
                result = bigquery_sink.flush(bigquery_sink.FlushRequest())
            self.assertEqual(result["rows_buffered"], 1)
            rows = Path(result["buffer_path"]).read_text().splitlines()
            self.assertEqual(len(rows), 1)
            self.assertEqual(json.loads(rows[0])["team_id"], "team-payments")
            runs = Path(tmp) / "runs"
            runs.mkdir()
            (runs / "v09.json").write_text(
                json.dumps(
                    {
                        "stage": "v0.09",
                        "timestamp": "now",
                        "steps": {
                            "matrix": {
                                "top_combo": "hybrid",
                                "e2e_corr_pct": 100,
                                "p95_ms": 42,
                            }
                        },
                    }
                )
            )
            (Path(tmp) / "soak_test.json").write_text(
                json.dumps(
                    {
                        "profile": "steady_enterprise",
                        "started_at": "now",
                        "windows": [
                            {
                                "window_index": 0,
                                "requests": 20,
                                "p95_ms": 42,
                                "correlation_rate_pct": 100,
                                "blocked": 3,
                                "errors_429": 0,
                                "errors_507": 0,
                            }
                        ],
                    }
                )
            )
            report = architecture_report.generate()
        self.assertIn("v0.09", report)
        self.assertIn("steady_enterprise", report)
        self.assertIn("simulation_traces", report)

    def test_insert_wire_shape_and_rejected_rows(self) -> None:
        response = mock.Mock()
        response.json.return_value = {"insertErrors": [{"index": 1}]}
        session = mock.MagicMock()
        session.__enter__.return_value = session
        session.post.return_value = response
        with (
            mock.patch.dict(
                os.environ,
                {"BIGQUERY_TABLE": "sample-project.telemetry_lab.simulation_traces"},
            ),
            mock.patch(
                "app.bigquery_sink.google.auth.default", return_value=(object(), None)
            ),
            mock.patch("app.bigquery_sink.AuthorizedSession", return_value=session),
        ):
            result = bigquery_sink._insert(
                [{"team_id": "team-cyber"}, {"team_id": "team-payments"}],
                ["one", "two"],
            )
        self.assertEqual(result, [1])
        request = session.post.call_args
        self.assertIn(
            "/projects/sample-project/datasets/telemetry_lab/tables/simulation_traces/insertAll",
            request.args[0],
        )
        self.assertEqual(request.kwargs["json"]["rows"][1]["insertId"], "two")

    def test_report_without_data_and_invalid_table(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = architecture_report.generate(Path(tmp))
            self.assertIn("No snapshots available", report)
            self.assertIn("No soak campaign available", report)
            with (
                mock.patch.dict(os.environ, {"BIGQUERY_TABLE": "invalid"}),
                self.assertRaises(ValueError),
            ):
                architecture_report.generate(Path(tmp))
