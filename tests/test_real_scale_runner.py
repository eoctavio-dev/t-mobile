import asyncio
import json
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import httpx

from scripts import real_scale_runner as runner


class ScaleRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_bucket_limits_request_rate(self) -> None:
        bucket = runner.TokenBucket(75)
        started = asyncio.get_running_loop().time()
        await asyncio.gather(*(bucket.acquire() for _ in range(5)))
        self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 4 / 75)
        with self.assertRaises(ValueError):
            runner.TokenBucket(0)

    async def test_token_refresh_and_rejected_token_are_coalesced(self) -> None:
        credentials = runner.IdentityToken(None)
        with mock.patch(
            "scripts.e2e_probe._gcloud", side_effect=["first", "second", "third"]
        ) as gcloud:
            self.assertEqual(
                await asyncio.gather(*(credentials.get() for _ in range(5))),
                ["first"] * 5,
            )
            self.assertEqual(
                await asyncio.gather(
                    *(credentials.get(rejected="first") for _ in range(5))
                ),
                ["second"] * 5,
            )
            credentials.created = time.monotonic() - 721
            self.assertEqual(await credentials.get(), "third")
        self.assertEqual(gcloud.call_count, 3)

    async def test_runner_records_real_response_correlation_and_401_retry(self) -> None:
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            if len(seen) == 1:
                return httpx.Response(401, json={})
            data = json.loads(request.content)
            number = int(data["agent_id"].split("-")[1])
            _, team = runner.identity(number - 1)
            otel = request.headers["x-otel-strategy"]
            trace = request.headers["traceparent"].split("-")[1]
            audit = request.headers["x-model-armor-mode"] == "audit_only"
            attack = data["prompt"] != "invoice"
            if attack and not audit:
                return httpx.Response(
                    403, json={"team_id": team, "armor_verdict": "BLOCKED"}
                )
            return httpx.Response(
                200,
                json={
                    "agent_id": data["agent_id"],
                    "team_id": team,
                    "armor_verdict": "FLAGGED" if attack else "ALLOWED",
                    "telemetry_debug": {"agent_trace_id": trace},
                    "tools_executed": [
                        {"mcp_trace_id": trace if otel == "w3c_full_otel" else "a" * 32}
                    ],
                },
            )

        original = httpx.AsyncClient
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                runner.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original(
                    transport=httpx.MockTransport(handler), **kw
                ),
            ),
            mock.patch("scripts.e2e_probe._gcloud", side_effect=["first", "second"]),
        ):
            output = Path(tmp) / "scale.jsonl"
            summary = await runner.run(
                "http://localhost", None, 18, 1, 10000, output, seed=76
            )
            rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(len(seen), 19)
        self.assertEqual(seen[0].headers["authorization"], "Bearer first")
        self.assertEqual(seen[1].headers["authorization"], "Bearer second")
        self.assertEqual(len(rows), 18)
        self.assertEqual(summary["seed"], 76)
        self.assertTrue(all(row["seed"] == 76 for row in rows))
        self.assertEqual(
            {row["armor_verdict"] for row in rows if row["attack"]},
            {"BLOCKED", "FLAGGED"},
        )
        plan = runner.execution_plan(18, 76)
        for row in rows:
            expected = plan[row["plan_index"]]
            self.assertEqual(row["agent_id"], expected.agent_id)
            self.assertEqual(row["team_id"], expected.team_id)
            self.assertEqual(row["logging_strategy"], expected.logging_strategy)
            self.assertEqual(row["otel_strategy"], expected.otel_strategy)
            self.assertEqual(row["attack"], expected.attack)
            self.assertEqual(row["armor_mode"], expected.armor_mode)

    def test_seeded_plan_has_50000_ids_and_nine_balanced_patterns(self) -> None:
        plan = runner.execution_plan(50000, 42)
        self.assertEqual(plan, runner.execution_plan(50000, 42))
        self.assertNotEqual(plan, runner.execution_plan(50000, 99))
        self.assertEqual(len({entry.agent_id for entry in plan}), 50000)
        self.assertEqual(runner.identity(0)[0], "agent-00001")
        self.assertEqual(runner.identity(49999)[0], "agent-50000")
        patterns = Counter(
            (entry.logging_strategy, entry.otel_strategy) for entry in plan
        )
        self.assertEqual(len(patterns), 9)
        self.assertLessEqual(max(patterns.values()) - min(patterns.values()), 1)
        self.assertEqual(
            {entry.armor_mode for entry in plan if entry.attack},
            {"audit_only", "enforce"},
        )
        self.assertTrue(
            all(
                entry.team_id == runner.identity(int(entry.agent_id[6:]) - 1)[1]
                for entry in plan
            )
        )
        with self.assertRaises(ValueError):
            runner.identity(50000)

    def test_traceparent_is_w3c_valid(self) -> None:
        value = runner.traceparent()
        self.assertRegex(value, r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
        self.assertNotEqual(int(value.split("-")[1], 16), 0)
        self.assertNotEqual(int(value.split("-")[2], 16), 0)
