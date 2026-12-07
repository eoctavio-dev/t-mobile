import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import e2e_probe


class ProbeTests(unittest.TestCase):
    def response(self, request: object, timeout: int) -> io.BytesIO:
        path = request.full_url
        if "/agentes/" in path:
            partial = request.headers.get("X-otel-strategy") == "partial_otel"
            trace = request.headers["Traceparent"].split("-")[1]
            body = {
                "telemetry_debug": {
                    "correlated": not partial,
                    "incoming_trace_id": trace,
                    "agent_trace_id": trace,
                },
                "tools_executed": [
                    {
                        "mcp_fallback": False,
                        "mcp_trace_id": "a" * 32 if partial else trace,
                    }
                ],
            }
        elif "/governance/" in path:
            team = path.rsplit("/", 1)[-1]
            body = {
                "team_id": team,
                "total_events": 1,
                "truncated": False,
                "pii_leaks_detected": 0,
                "records": [{"team_id": team}],
            }
        elif path.endswith("/benchmark/matrix"):
            body = {
                "ranking": [
                    {
                        "combination_id": "hybrid_log_views+w3c_full_otel",
                        "e2e_correlation_pct": 100.0,
                        "p95_ms": 42,
                    }
                ]
            }
        else:
            body = {
                "rows": [
                    {
                        "agents": 5,
                        "concurrency": 2,
                        "combination_id": "hybrid_log_views+w3c_full_otel",
                        "p95_ms": 43,
                        "success_rate_pct": 100,
                    }
                ]
            }
        return io.BytesIO(json.dumps(body).encode())

    def test_individual_and_chained_probes_and_compare(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"DATASET_DIR": tmp}),
            mock.patch("urllib.request.urlopen", side_effect=self.response),
            mock.patch("scripts.e2e_probe.os.access", return_value=False),
            redirect_stdout(io.StringIO()) as output,
        ):
            for command in ("w3c", "broken", "governance"):
                self.assertEqual(
                    e2e_probe.main(
                        ["--base-url", "http://localhost", "--token", "", command]
                    ),
                    0,
                )
            for stage in ("v0.08", "v0.09"):
                self.assertEqual(
                    e2e_probe.main(
                        [
                            "--base-url",
                            "http://localhost",
                            "--token",
                            "",
                            "chain",
                            "--stage",
                            stage,
                        ]
                    ),
                    0,
                )
            self.assertEqual(len(list((Path(tmp) / "runs").glob("*.json"))), 2)
            self.assertEqual(e2e_probe.main(["compare"]), 0)
        self.assertIn("v0.08", output.getvalue())
        self.assertIn("v0.09", output.getvalue())
        self.assertIn("matrix_e2e_corr_pct", output.getvalue())

    def test_mcp_fallback_and_invalid_stage_fail_explicitly(self) -> None:
        bad = {
            "telemetry_debug": {
                "correlated": True,
                "incoming_trace_id": "b" * 32,
                "agent_trace_id": "b" * 32,
            },
            "tools_executed": [{"mcp_fallback": True, "mcp_trace_id": None}],
        }
        with (
            mock.patch("scripts.e2e_probe._request", return_value=bad),
            mock.patch("secrets.token_hex", return_value="b" * 32),
            self.assertRaisesRegex(ValueError, "remote MCP"),
        ):
            e2e_probe._run_step("w3c", "http://localhost", "")
        with self.assertRaisesRegex(ValueError, "stage"):
            e2e_probe._chain("../invalid", "http://localhost", "")
