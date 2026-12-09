import asyncio
import json
import os
import socket
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import httpx

from app import architecture_report, bigquery_sink, governance_views
from app.main import app
from scripts import soak_campaign


class SoakTests(unittest.IsolatedAsyncioTestCase):
    async def test_scale_lifespan_flushes_on_shutdown(self) -> None:
        with (
            mock.patch.dict(os.environ, {"SCALE_MODE": "true"}),
            mock.patch(
                "app.bigquery_sink.flush",
                return_value={"status": "inserted", "rows_processed": 1},
            ) as flush,
        ):
            async with bigquery_sink.scale_lifespan(app):
                pass
        flush.assert_called_once()

    async def test_periodic_scale_flush_warns_on_dropped_events(self) -> None:
        with (
            mock.patch(
                "app.bigquery_sink.asyncio.sleep",
                side_effect=[None, asyncio.CancelledError],
            ),
            mock.patch(
                "app.bigquery_sink.flush",
                return_value={"status": "inserted", "events_dropped": True},
            ),
            self.assertLogs(bigquery_sink.logger, level="WARNING") as logs,
            self.assertRaises(asyncio.CancelledError),
        ):
            await bigquery_sink._periodic_scale_flush()
        self.assertIn("incomplete", logs.output[0])

    async def test_profiles_and_campaign_windows(self) -> None:
        steady = soak_campaign.plan("steady_enterprise", 0, 3)
        self.assertEqual(len(steady), 3)
        self.assertEqual(sum(case["prompt"] != "invoice" for case in steady), 1)
        self.assertEqual(
            {
                case["team"]
                for index in range(4)
                for case in soak_campaign.plan("steady_enterprise", index, 4)
            },
            set(soak_campaign.TEAMS),
        )
        surge = soak_campaign.plan("traffic_surge_and_attack", 2, 4)
        self.assertEqual(len(surge), 3)
        self.assertEqual(len(soak_campaign.plan("traffic_surge_and_attack", 0, 4)), 2)
        self.assertEqual(
            {case["logging"] for case in surge},
            {"centralized_sinks", "hybrid_log_views"},
        )
        self.assertEqual(
            {
                case["mode"]
                for index in range(4)
                for case in soak_campaign.plan("traffic_surge_and_attack", index, 4)
                if case["prompt"] != "invoice"
            },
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
        self.assertEqual(saved["windows"][0]["blocked"], 1)
        self.assertEqual(saved["windows"][0]["correlation_rate_pct"], 100)
        self.assertEqual(saved["windows"][0]["mcp_spikes"], 2)

    async def test_transient_network_retries_for_gateway_and_flush(self) -> None:
        for error in (
            urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, "temporary")),
            httpx.ConnectError("[Errno -3] Temporary failure in name resolution"),
            httpx.ConnectError("All connection attempts failed"),
        ):
            for path in ("/gateway/v1/invoke", "/telemetry/flush-bigquery"):
                client = mock.AsyncMock()
                client.post.side_effect = [error] * 4 + [httpx.Response(200)]
                with (
                    self.subTest(error=type(error).__name__, path=path),
                    mock.patch(
                        "scripts.soak_campaign.asyncio.sleep",
                        new_callable=mock.AsyncMock,
                    ) as sleep,
                ):
                    response = await soak_campaign._post(client, path, json={})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(client.post.await_count, 5)
                self.assertEqual(
                    sleep.await_args_list, [mock.call(x) for x in (0.5, 1.0, 2.0, 4.0)]
                )

    async def test_permanent_and_exhausted_network_errors_are_reported(self) -> None:
        for error, attempts in (
            (urllib.error.URLError(socket.gaierror(socket.EAI_NONAME, "not found")), 1),
            (httpx.ConnectError("CERTIFICATE_VERIFY_FAILED"), 1),
            (httpx.ConnectError("Temporary failure in name resolution"), 5),
        ):
            client = mock.AsyncMock()
            client.post.side_effect = error
            with (
                self.subTest(error=error),
                mock.patch(
                    "scripts.soak_campaign.asyncio.sleep", new_callable=mock.AsyncMock
                ) as sleep,
                self.assertRaises(type(error)),
            ):
                await soak_campaign._post(client, "/gateway/v1/invoke", json={})
            self.assertEqual(client.post.await_count, attempts)
            self.assertEqual(sleep.await_count, attempts - 1)

    async def test_window_concurrency_is_bounded(self) -> None:
        active = 0
        peak = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal active, peak
            if request.url.path == "/telemetry/flush-bigquery":
                return httpx.Response(200, json={"status": "empty"})
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            body = json.loads(request.content)
            if body["prompt"] != "invoice":
                return httpx.Response(403, json={"verdict": "BLOCKED"})
            return httpx.Response(200, json={"verdict": "ALLOWED"})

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
            await soak_campaign.run_campaign(
                "http://localhost",
                "",
                "traffic_surge_and_attack",
                1,
                1,
                Path(tmp),
                windows=1,
            )
        self.assertEqual(peak, 2)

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


class SoakCliTests(unittest.TestCase):
    def test_cloud_run_url_is_used_without_gcloud(self) -> None:
        with (
            mock.patch.dict(
                os.environ,
                {"CLOUD_RUN_URL": "http://localhost:8080", "TOKEN": ""},
                clear=True,
            ),
            mock.patch("scripts.e2e_probe._gcloud") as gcloud,
            mock.patch(
                "scripts.soak_campaign.run_campaign",
                new_callable=mock.AsyncMock,
                return_value={"path": "/tmp/result.json"},
            ) as campaign,
        ):
            self.assertEqual(soak_campaign.main(["--duration-minutes", "1"]), 0)
        self.assertEqual(campaign.await_args.args[:2], ("http://localhost:8080", ""))
        gcloud.assert_not_called()


class SinkAndReportTests(unittest.TestCase):
    def setUp(self) -> None:
        with governance_views._lock:
            governance_views._export_events.clear()
            governance_views._sequence = 0
        bigquery_sink._cursor = 0

    def test_report_summarizes_real_scale_observations(self) -> None:
        rows = [
            {
                "logging_strategy": "hybrid_log_views",
                "otel_strategy": "w3c_full_otel",
                "accepted": True,
                "correlated": True,
                "http_latency_ms": 12.5,
            },
            {
                "logging_strategy": "hybrid_log_views",
                "otel_strategy": "w3c_full_otel",
                "accepted": False,
                "correlated": None,
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "real_scale_20261209.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows))
            report = architecture_report.generate(Path(tmp))
        self.assertIn("hybrid_log_views | w3c_full_otel | 2 | 1 | 1/1 | 12.5", report)
        self.assertIn("not Cloud Trace ingestion", report)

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
            self.assertIn("No campaign windows available", report)
            self.assertIn("No live validation", report)
            self.assertIn("not managed Google Cloud Model Armor", report)
            with (
                mock.patch.dict(os.environ, {"BIGQUERY_TABLE": "invalid"}),
                self.assertRaises(ValueError),
            ):
                architecture_report.generate(Path(tmp))

    def test_report_trends_flushes_and_ignores_newer_server_copy(self) -> None:
        windows = [
            {
                "window_index": index,
                "requests": 5,
                "blocked": blocked,
                "p95_ms": latency,
                "correlation_rate_pct": rate,
                "errors_429": 0,
                "errors_507": 0,
                **({"flush": flush} if flush is not None else {}),
            }
            for index, latency, rate, blocked, flush in (
                (
                    0,
                    30,
                    100,
                    1,
                    {
                        "status": "inserted",
                        "rows_processed": 6,
                        "rows_buffered": 0,
                        "events_dropped": False,
                    },
                ),
                (
                    1,
                    120,
                    40,
                    2,
                    {
                        "status": "buffered_fallback",
                        "rows_processed": 5,
                        "rows_buffered": 3,
                        "events_dropped": True,
                    },
                ),
                (2, 50, 90, 0, None),
            )
        ]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            runner = directory / "soak_otel_drift_incident_20261208.json"
            runner.write_text(
                json.dumps(
                    {
                        "profile": "otel_drift_incident",
                        "started_at": "now",
                        "windows": windows,
                    }
                )
            )
            server = directory / "soak_otel_drift_incident_server_abc.json"
            server.write_text(
                json.dumps(
                    {"profile": "server-copy", "started_at": "later", "windows": []}
                )
            )
            os.utime(runner, (1, 1))
            report = architecture_report.generate(directory)
        self.assertIn("Trend Analysis & Soak Campaign Findings", report)
        self.assertIn(
            "Production Readiness Checklist (Sandbox vs. Enterprise GCP)", report
        )
        self.assertIn("Peak P95: 120 ms (window 1)", report)
        self.assertIn("3/15 requests (20.00%", report)
        self.assertIn("baseline 100.00%; minimum 40.00% at window 1", report)
        self.assertIn(
            "rose to 90.00% at window 2; pre-drop level restoration not observed",
            report,
        )
        self.assertIn("| 1 | buffered_fallback | 5 | 3 | True |", report)
        self.assertIn("| 2 | unknown | unknown | unknown | unknown |", report)
        self.assertNotIn("server-copy", report)

    def test_report_trend_missing_data_and_recovery(self) -> None:
        def window(index: int, rate: float | None) -> dict[str, object]:
            return {
                "window_index": index,
                "requests": 0,
                "blocked": 0,
                "p95_ms": None,
                "correlation_rate_pct": rate,
            }

        missing = "\n".join(architecture_report._findings([window(0, None)]))
        self.assertIn("Peak P95: unavailable", missing)
        self.assertIn("blocking rate: unavailable", missing)
        self.assertIn("W3C correlation: unavailable", missing)
        self.assertIn("BigQuery flush status and rows processed: unavailable", missing)
        recovered = "\n".join(
            architecture_report._findings(
                [window(0, 100), window(1, 0), window(2, 100)]
            )
        )
        self.assertIn("pre-drop level restoration observed", recovered)
        no_recovery = "\n".join(
            architecture_report._findings([window(0, 100), window(1, 0)])
        )
        self.assertIn("No correlation recovery observed", no_recovery)
        steady = "\n".join(architecture_report._findings([window(0, 100)]))
        self.assertIn("No correlation drop", steady)
        initially_low = "\n".join(
            architecture_report._findings(
                [window(0, 0), window(1, 100), window(2, 0), window(3, 100)]
            )
        )
        self.assertIn(
            "dropped from 100.00% at window 1 to 0.00% at window 2", initially_low
        )
        self.assertIn("pre-drop level restoration observed", initially_low)
        invalid = window(0, 101)
        with self.assertRaisesRegex(ValueError, "correlation_rate_pct"):
            architecture_report._findings([invalid])
        invalid = {**window(0, 100), "blocked": 1}
        with self.assertRaisesRegex(ValueError, "exceeds requests"):
            architecture_report._findings([invalid])

    def test_closeout_order_and_stop_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            fake = directory / "make-stub"
            fake.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\n'
                'if [ "$1" = "$FAIL_AT" ]; then exit 7; fi\n'
            )
            fake.chmod(0o755)
            calls = directory / "calls"
            env = {**os.environ, "CALLS": str(calls), "FAIL_AT": ""}
            command = [
                "make",
                "closeout",
                f"MAKE={fake}",
                "PROFILE=ignored",
                "STAGE=ignored",
            ]
            root = Path(__file__).resolve().parents[1]
            result = subprocess.run(
                command,
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = [
                "verify",
                "demo-client",
                "soak-run DURATION=2 INTERVAL=15 PROFILE=otel_drift_incident",
                "probe-chain STAGE=v0.12.02",
                "probe-compare",
                "final-report",
            ]
            self.assertEqual(calls.read_text().splitlines(), expected)
            calls.unlink()
            env["FAIL_AT"] = "soak-run"
            result = subprocess.run(
                command,
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text().splitlines(), expected[:3])
