import json
import unittest

import httpx

from app import dlp, mcp_tools, telemetry
from app.agents import AGENTS
from app.main import app

INCOMING_TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"
TRACEPARENT = f"00-{INCOMING_TRACE_ID}-00f067aa0ba902b7-01"
PII_PROMPT = "cliente 123-45-6789 escribe a juan.perez@example.com"


def trace_id_of(span) -> str:
    return format(span.context.trace_id, "032x")


class W3CPropagationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        telemetry.span_exporter.clear()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def invoke(
        self, agent_id: str, prompt: str = "hola", headers: dict | None = None
    ) -> tuple[httpx.Response, list[dict]]:
        with self.assertLogs(telemetry.mcp_logger, level="INFO") as captured:
            response = await self.client.post(
                f"/agentes/{agent_id}/invoke",
                json={"prompt": prompt},
                headers=headers,
            )
        logs = [json.loads(record.getMessage()) for record in captured.records]
        return response, logs

    def spans_named(self, prefix: str) -> list:
        return [
            s
            for s in telemetry.span_exporter.get_finished_spans()
            if s.name.startswith(prefix)
        ]

    async def test_known_traceparent_is_correlated_end_to_end(self) -> None:
        response, logs = await self.invoke(
            "agent-payments-0001", headers={"traceparent": TRACEPARENT}
        )

        self.assertEqual(response.status_code, 200)
        debug = response.json()["telemetry_debug"]
        (agent_span,) = self.spans_named("agent.invoke")
        tool_spans = self.spans_named("mcp.tool.")

        self.assertEqual(
            len(tool_spans), len(AGENTS["agent-payments-0001"].allowed_tools)
        )
        self.assertEqual(trace_id_of(agent_span), INCOMING_TRACE_ID)
        for tool_span in tool_spans:
            self.assertEqual(trace_id_of(tool_span), INCOMING_TRACE_ID)
            # El contexto inyectado hace del span del agente el padre de la herramienta.
            self.assertEqual(tool_span.parent.span_id, agent_span.context.span_id)

        for log in logs:
            self.assertTrue(
                log[dlp.TRACE_FIELD].endswith(f"/traces/{INCOMING_TRACE_ID}")
            )
        self.assertEqual(
            logs[-1][dlp.SPAN_FIELD], format(tool_spans[-1].context.span_id, "016x")
        )

        self.assertEqual(debug["trace_id"], INCOMING_TRACE_ID)
        self.assertEqual(debug["span_id"], logs[-1][dlp.SPAN_FIELD])
        self.assertIs(debug["correlated"], True)
        self.assertIs(debug["structured_log"], True)
        self.assertEqual(debug["log_payload"], logs[-1])

    async def test_log_records_are_structured_json_payloads(self) -> None:
        profile = AGENTS["agent-payments-0001"]

        _, logs = await self.invoke("agent-payments-0001")

        self.assertEqual(len(logs), 1 + len(profile.allowed_tools))
        agent_log, *tool_logs = logs
        self.assertIsNone(agent_log["tool_name"])
        self.assertEqual([log["tool_name"] for log in tool_logs], profile.allowed_tools)
        for log in logs:
            self.assertEqual(log["agent_id"], profile.agent_id)
            self.assertEqual(log["team_id"], profile.team_id)
            self.assertTrue(log[dlp.TRACE_FIELD])
            self.assertTrue(log[dlp.SPAN_FIELD])

    async def test_without_traceparent_generates_and_propagates_root_trace(
        self,
    ) -> None:
        response, logs = await self.invoke("agent-payments-0001")

        debug = response.json()["telemetry_debug"]
        trace_id = debug["trace_id"]
        self.assertRegex(trace_id, r"^[0-9a-f]{32}$")
        self.assertNotEqual(trace_id, "0" * 32)
        self.assertNotEqual(trace_id, INCOMING_TRACE_ID)

        (agent_span,) = self.spans_named("agent.invoke")
        tool_spans = self.spans_named("mcp.tool.")
        self.assertTrue(tool_spans)
        for span in (agent_span, *tool_spans):
            self.assertEqual(trace_id_of(span), trace_id)
        for log in logs:
            self.assertTrue(log[dlp.TRACE_FIELD].endswith(f"/traces/{trace_id}"))
        self.assertIsNone(debug["incoming_trace_id"])
        self.assertIs(debug["correlated"], False)
        self.assertIs(debug["structured_log"], True)

    async def test_malformed_traceparent_falls_back_to_new_trace(self) -> None:
        response, _ = await self.invoke(
            "agent-support-0001", headers={"traceparent": "not-a-traceparent"}
        )

        debug = response.json()["telemetry_debug"]
        self.assertIsNone(debug["incoming_trace_id"])
        self.assertIs(debug["correlated"], False)
        self.assertRegex(debug["trace_id"], r"^[0-9a-f]{32}$")

    async def test_pii_is_redacted_without_losing_correlation_fields(self) -> None:
        response, logs = await self.invoke(
            "agent-payments-0001", PII_PROMPT, headers={"traceparent": TRACEPARENT}
        )

        for log in (*logs, response.json()["telemetry_debug"]["log_payload"]):
            serialized = json.dumps(log)
            self.assertNotIn("123-45-6789", serialized)
            self.assertNotIn("juan.perez@example.com", serialized)
            self.assertIn("[REDACTED_SSN]", log["message"])
            self.assertIn("[REDACTED_EMAIL]", log["message"])
            self.assertTrue(log[dlp.TRACE_FIELD].endswith(INCOMING_TRACE_ID))
            self.assertTrue(log[dlp.SPAN_FIELD])

    async def test_executes_only_the_tools_allowed_for_the_agent(self) -> None:
        for agent_id, profile in AGENTS.items():
            response, logs = await self.invoke(agent_id)

            tools = response.json()["tools_executed"]
            self.assertEqual([t["tool"] for t in tools], profile.allowed_tools)
            for tool in tools:
                self.assertEqual(tool["status"], "success")
                self.assertGreater(tool["latency_ms"], 0)
            self.assertEqual(len(logs), 1 + len(profile.allowed_tools))


class McpToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_tool_is_rejected(self) -> None:
        with self.assertRaises(KeyError):
            await mcp_tools.run_tool(
                "not_in_catalog",
                profile=AGENTS["agent-support-0001"],
                prompt="hola",
                headers={},
            )


class DlpTests(unittest.TestCase):
    def test_redaction_runs_before_the_record_is_built(self) -> None:
        record = dlp.build_log_record(
            severity="INFO",
            message="ssn 123-45-6789 mail a@b.com",
            agent_id="agent-x",
            team_id="team-x",
            tool_name="tool",
            trace_id="a" * 32,
            span_id="b" * 16,
        )

        self.assertEqual(record["message"], "ssn [REDACTED_SSN] mail [REDACTED_EMAIL]")
        self.assertEqual(record[dlp.TRACE_FIELD], f"projects/lab/traces/{'a' * 32}")
        self.assertEqual(record[dlp.SPAN_FIELD], "b" * 16)


if __name__ == "__main__":
    unittest.main()
