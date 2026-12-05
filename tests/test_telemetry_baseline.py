import unittest

import httpx

from app import dlp, mcp_tools, telemetry
from app.agents import AGENTS
from app.main import app

INCOMING_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{INCOMING_TRACE_ID}-00f067aa0ba902b7-01"
PII_PROMPT = "cliente 123-45-6789 escribe a juan.perez@example.com"


class TelemetryBaselineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        telemetry.span_exporter.clear()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def invoke(
        self, agent_id: str, prompt: str = "hola", headers: dict | None = None
    ) -> tuple[httpx.Response, list[str]]:
        with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
            response = await self.client.post(
                f"/agentes/{agent_id}/invoke",
                json={"prompt": prompt},
                headers=headers,
            )
        return response, captured.output

    async def test_executes_only_the_tools_allowed_for_the_agent(self) -> None:
        for agent_id, profile in AGENTS.items():
            response, logs = await self.invoke(agent_id)

            self.assertEqual(response.status_code, 200)
            tools = response.json()["tools_executed"]
            self.assertEqual([t["tool"] for t in tools], profile.allowed_tools)
            for tool in tools:
                self.assertEqual(tool["status"], "success")
                self.assertGreater(tool["latency_ms"], 0)
                self.assertIsInstance(tool["result"], dict)
            self.assertEqual(len(logs), len(profile.allowed_tools))

    async def test_pii_is_redacted_in_the_log_message(self) -> None:
        response, logs = await self.invoke("agent-payments-0001", PII_PROMPT)

        payload = response.json()["telemetry_debug"]["log_payload"]
        for text in (payload, *logs):
            self.assertNotIn("123-45-6789", text)
            self.assertNotIn("juan.perez@example.com", text)
            self.assertIn("[REDACTED_SSN]", text)
            self.assertIn("[REDACTED_EMAIL]", text)

    async def test_traceparent_is_not_propagated_and_log_is_orphaned(self) -> None:
        response, logs = await self.invoke(
            "agent-payments-0001",
            PII_PROMPT,
            headers={"traceparent": TRACEPARENT},
        )

        debug = response.json()["telemetry_debug"]
        self.assertEqual(debug["incoming_traceparent"], TRACEPARENT)
        self.assertEqual(debug["incoming_trace_id"], INCOMING_TRACE_ID)
        self.assertNotEqual(debug["trace_id"], INCOMING_TRACE_ID)
        self.assertIs(debug["correlated"], False)

        # El log es texto plano sin campos estructurados de correlación.
        for text in (debug["log_payload"], *logs):
            self.assertNotIn("logging.googleapis.com/trace", text)
            self.assertNotIn("logging.googleapis.com/spanId", text)
            self.assertNotIn(debug["trace_id"], text)

        # Todos los spans emitidos pertenecen a una traza nueva, ajena a la recibida.
        spans = telemetry.span_exporter.get_finished_spans()
        self.assertTrue(spans)
        self.assertEqual(
            {format(s.context.trace_id, "032x") for s in spans}, {debug["trace_id"]}
        )
        self.assertTrue(any(s.name.startswith("mcp.tool.") for s in spans))

    async def test_without_traceparent_is_also_uncorrelated(self) -> None:
        response, _ = await self.invoke("agent-support-0001")

        debug = response.json()["telemetry_debug"]
        self.assertIsNone(debug["incoming_trace_id"])
        self.assertIs(debug["correlated"], False)

    async def test_malformed_traceparent_is_ignored(self) -> None:
        response, _ = await self.invoke(
            "agent-support-0001", headers={"traceparent": "not-a-traceparent"}
        )

        debug = response.json()["telemetry_debug"]
        self.assertEqual(debug["incoming_traceparent"], "not-a-traceparent")
        self.assertIsNone(debug["incoming_trace_id"])


class McpToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_tool_is_rejected(self) -> None:
        with self.assertRaises(KeyError):
            await mcp_tools.run_tool("not_in_catalog")


class DlpTests(unittest.TestCase):
    def test_sanitize_record_keeps_structured_fields_and_masks_strings(self) -> None:
        record = {"message": "ssn 123-45-6789", "attempt": 2}

        self.assertEqual(
            dlp.sanitize_record(record),
            {"message": "ssn [REDACTED_SSN]", "attempt": 2},
        )

    def test_to_text_payload_drops_correlation_fields(self) -> None:
        record = {
            "message": "hola",
            "logging.googleapis.com/trace": "projects/lab/traces/abc",
            "logging.googleapis.com/spanId": "def",
        }

        self.assertEqual(dlp.to_text_payload(record), "message=hola")


if __name__ == "__main__":
    unittest.main()
