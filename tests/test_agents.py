import unittest
import uuid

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
        self.assertLess(body["duration_ms"], profile.base_latency_ms * 2)

    async def test_invoke_keeps_provided_request_id(self) -> None:
        response = await self.client.post(
            "/agentes/agent-support-0001/invoke",
            json={"prompt": "hola", "test_request_id": "req-123"},
        )

        self.assertEqual(response.json()["test_request_id"], "req-123")


if __name__ == "__main__":
    unittest.main()
