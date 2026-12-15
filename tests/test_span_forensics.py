import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from scripts import real_scale_runner


class SpanForensicsTests(unittest.IsolatedAsyncioTestCase):
    async def test_observed_ids_and_missing_context_in_jsonl(self) -> None:
        responses = [
            httpx.Response(
                200,
                json={
                    "span_id": "1" * 16,
                    "telemetry_debug": {"agent_span_id": "2" * 16},
                    "tools_executed": [
                        {"mcp_span_id": "3" * 16},
                        {"mcp_span_id": "4" * 16},
                        {"mcp_span_id": "0" * 16},
                        {"mcp_span_id": "5" * 16, "mcp_fallback": True},
                    ],
                },
            ),
            httpx.Response(
                403,
                json={
                    "span_id": "6" * 16,
                    "armor_verdict": "BLOCKED",
                    "telemetry_debug": {},
                },
            ),
            httpx.Response(200, text="not JSON"),
        ]
        original_client = httpx.AsyncClient
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                real_scale_runner.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original_client(
                    transport=httpx.MockTransport(lambda request: responses.pop(0)),
                    **kw,
                ),
            ),
        ):
            output = Path(tmp) / "spans.jsonl"
            await real_scale_runner.run("http://localhost", "", 3, 1, 10000, output)
            rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(rows[0]["gateway_span_id"], "1" * 16)
        self.assertEqual(rows[0]["agent_span_id"], "2" * 16)
        self.assertEqual(rows[0]["mcp_span_ids"], ["3" * 16, "4" * 16])
        self.assertIsNone(rows[0]["otel_collector_span_id"])
        self.assertEqual(rows[1]["gateway_span_id"], "6" * 16)
        for row in rows[1:]:
            self.assertIsNone(row["agent_span_id"])
            self.assertEqual(row["mcp_span_ids"], [])
            self.assertIsNone(row["otel_collector_span_id"])
        self.assertIsNone(rows[2]["gateway_span_id"])

    def test_invalid_span_ids_are_not_reported(self) -> None:
        observed = real_scale_runner.observed_span_ids(
            {
                "span_id": "0" * 16,
                "telemetry_debug": {
                    "agent_span_id": "NOT-A-SPAN",
                    "otel_collector_span_id": "7" * 16,
                },
                "tools_executed": [{"mcp_span_id": "a" * 15}, None],
            }
        )
        self.assertIsNone(observed["gateway_span_id"])
        self.assertIsNone(observed["agent_span_id"])
        self.assertEqual(observed["mcp_span_ids"], [])
        self.assertEqual(observed["otel_collector_span_id"], "7" * 16)
