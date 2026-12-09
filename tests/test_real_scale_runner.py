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
            _, team, _, otel = runner.identity(number - 1)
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
            summary = await runner.run("http://localhost", None, 9, 1, 10000, output)
            rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(len(seen), 10)
        self.assertEqual(seen[0].headers["authorization"], "Bearer first")
        self.assertEqual(seen[1].headers["authorization"], "Bearer second")
        self.assertEqual(len(rows), 9)
        self.assertEqual(sum(row["correlated"] for row in rows), 3)

    def test_50000_ids_and_nine_balanced_patterns(self) -> None:
        identities = [runner.identity(index) for index in range(50000)]
        self.assertEqual(len({entry[0] for entry in identities}), 50000)
        self.assertEqual(identities[0][0], "agent-00001")
        self.assertEqual(identities[-1][0], "agent-50000")
        patterns = Counter((entry[2], entry[3]) for entry in identities)
        self.assertEqual(len(patterns), 9)
        self.assertLessEqual(max(patterns.values()) - min(patterns.values()), 1)
        with self.assertRaises(ValueError):
            runner.identity(50000)

    def test_traceparent_is_w3c_valid(self) -> None:
        value = runner.traceparent()
        self.assertRegex(value, r"^00-[0-9a-f]{32}-[0-9a-f]{16}-01$")
        self.assertNotEqual(int(value.split("-")[1], 16), 0)
        self.assertNotEqual(int(value.split("-")[2], 16), 0)
