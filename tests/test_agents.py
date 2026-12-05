import unittest
import uuid
from unittest import mock

import httpx

from app.agents import AGENTS
from app.main import app


class AgentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        )

    async def asyncTearDown(self) -> None:
        await self.client.aclose()

    async def test_list_returns_five_agents(self) -> None:
        response = await self.client.get("/agentes")

        self.assertEqual(response.status_code, 200)
        profiles = response.json()
        self.assertEqual(
            {p["agent_id"] for p in profiles},
            {
                "agent-network-0001",
                "agent-network-0002",
                "agent-cyber-0001",
                "agent-payments-0001",
                "agent-support-0001",
            },
        )
        for profile in profiles:
            self.assertEqual(
                set(profile),
                {
                    "agent_id",
                    "team_id",
                    "project_id",
                    "model_provider",
                    "base_latency_ms",
                    "allowed_tools",
                },
            )

    async def test_invoke_unknown_agent_returns_404(self) -> None:
        response = await self.client.post(
            "/agentes/agent-unknown-9999/invoke", json={"prompt": "hola"}
        )

        self.assertEqual(response.status_code, 404)

    async def test_invoke_generates_request_id_and_reports_duration(self) -> None:
        response = await self.client.post(
            "/agentes/agent-support-0001/invoke", json={"prompt": "hola"}
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        profile = AGENTS["agent-support-0001"]
        self.assertEqual(body["agent_id"], profile.agent_id)
        self.assertEqual(body["team_id"], profile.team_id)
        self.assertEqual(body["project_id"], profile.project_id)
        self.assertEqual(body["status"], "success")
        uuid.UUID(body["test_request_id"])
        self.assertGreaterEqual(body["duration_ms"], profile.base_latency_ms * 0.5)

    async def test_invoke_latency_stays_within_jitter_bounds(self) -> None:
        profile = AGENTS["agent-support-0001"]

        # Se valida el retraso solicitado, no el tiempo de reloj, que varía por runner.
        with mock.patch("app.main.asyncio.sleep", new_callable=mock.AsyncMock) as sleep:
            for _ in range(20):
                await self.client.post(
                    "/agentes/agent-support-0001/invoke", json={"prompt": "hola"}
                )

        # Cada invocación espera primero la latencia del agente y luego una por herramienta.
        calls_per_invoke = 1 + len(profile.allowed_tools)
        agent_calls = sleep.await_args_list[::calls_per_invoke]
        delays_ms = [call.args[0] * 1000 for call in agent_calls]
        self.assertEqual(len(sleep.await_args_list), 20 * calls_per_invoke)
        self.assertEqual(len(delays_ms), 20)
        for delay in delays_ms:
            self.assertGreaterEqual(delay, profile.base_latency_ms * 0.5)
            self.assertLessEqual(delay, profile.base_latency_ms * 1.5)
        self.assertGreater(len(set(delays_ms)), 1)

    async def test_invoke_keeps_provided_request_id(self) -> None:
        response = await self.client.post(
            "/agentes/agent-support-0001/invoke",
            json={"prompt": "hola", "test_request_id": "req-123"},
        )

        self.assertEqual(response.json()["test_request_id"], "req-123")


if __name__ == "__main__":
    unittest.main()
