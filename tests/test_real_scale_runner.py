import asyncio
import gzip
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import httpx

from scripts import real_scale_runner as runner


class ScaleRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_gzip_output_does_not_replace_existing_file(self) -> None:
        original = httpx.AsyncClient

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={})

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(
                runner.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original(
                    transport=httpx.MockTransport(handler), **kw
                ),
            ),
        ):
            output = Path(tmp) / "scale.jsonl.gz"
            await runner.run("http://localhost", "", 1, 1, 1000, output)
            with gzip.open(output, "rt", encoding="utf-8") as file:
                row = json.loads(file.read())
            self.assertIsNone(row["utilization_rho"])
            self.assertIsNone(row["gateway_armor_ms"])
            self.assertIsNone(row["total_cost_usd_1m"])
            before = output.read_bytes()
            with self.assertRaises(FileExistsError):
                await runner.run("http://localhost", "", 1, 1, 1000, output)
            self.assertEqual(output.read_bytes(), before)

    async def test_seeded_fault_mode_records_deterministic_decisions(self) -> None:
        original = httpx.AsyncClient

        def handler(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            number = int(data["agent_id"].split("-")[1])
            _, team = runner.identity(number - 1)
            trace = request.headers["traceparent"].split("-")[1]
            injected = request.headers["x-lab-fault-type"]
            self.assertNotIn("x-fault-mode", request.headers)
            if injected == "ARMOR_FALSE_POSITIVE_403":
                return httpx.Response(
                    403,
                    json={
                        "team_id": team,
                        "armor_verdict": "BLOCKED",
                        "span_id": "1" * 16,
                    },
                )
            return httpx.Response(
                200,
                json={
                    "agent_id": data["agent_id"],
                    "team_id": team,
                    "armor_verdict": "ALLOWED",
                    "span_id": "1" * 16,
                    "duration_ms": 1,
                    "telemetry_debug": {
                        "agent_trace_id": trace,
                        "agent_span_id": "2" * 16,
                        "gateway_armor_ms": 0.1,
                    },
                    "tools_executed": [
                        {
                            "mcp_trace_id": trace,
                            "mcp_span_id": "3" * 16,
                            "latency_ms": 0.5,
                        }
                    ],
                },
            )

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {
                    "COMPUTE_COST_USD_1M": "1.2",
                    "LOGGING_COST_USD_1M": "0.3",
                    "TRACE_COST_USD_1M": "0.1",
                },
            ),
            mock.patch.object(
                runner.httpx,
                "AsyncClient",
                side_effect=lambda **kw: original(
                    transport=httpx.MockTransport(handler), **kw
                ),
            ),
        ):
            output = Path(tmp) / "scale.jsonl"
            await runner.run(
                "http://localhost",
                "",
                8,
                1,
                10000,
                output,
                seed=42,
                fault_mode="stochastic_seed",
                fault_rate=0.8,
                fault_types=["MCP_LATENCY_SPIKE"],
            )
            rows = [json.loads(line) for line in output.read_text().splitlines()]
        self.assertTrue(
            any(row["injected_fault"] == "MCP_LATENCY_SPIKE" for row in rows)
        )
        self.assertTrue(all(row["prompting_version"] == "v0.15.01" for row in rows))
        self.assertTrue(all(row["otel_dropped_spans"] is None for row in rows))
        self.assertTrue(all(row["total_cost_usd_1m"] == 1.6 for row in rows))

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
            usage = {
                "input_tokens": 2,
                "output_tokens": 5,
                "total_tokens": 7,
                "token_usage_source": "estimated_utf8_bytes_div_4",
            }
            if attack and not audit:
                return httpx.Response(
                    403,
                    json={
                        "team_id": team,
                        "armor_verdict": "BLOCKED",
                        "telemetry_debug": {
                            **usage,
                            "output_tokens": 0,
                            "total_tokens": 2,
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "agent_id": data["agent_id"],
                    "team_id": team,
                    "armor_verdict": "FLAGGED" if attack else "ALLOWED",
                    "telemetry_debug": {"agent_trace_id": trace, **usage},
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
        self.assertEqual(summary["idSeed"], "76")
        self.assertTrue(all(row["seed"] == 76 for row in rows))
        self.assertTrue(all(row["idSeed"] == "76" for row in rows))
        for field in ("input_tokens", "output_tokens", "total_tokens"):
            self.assertEqual(summary[field], sum(row[field] for row in rows))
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
            self.assertEqual(row["input_tokens"], 2)
            self.assertEqual(row["total_tokens"], 2 + row["output_tokens"])
            self.assertEqual(row["token_usage_source"], "estimated_utf8_bytes_div_4")

    async def test_transient_retries_preserve_status_for_non_json(self) -> None:
        outcomes = [
            httpx.ConnectError("network unavailable"),
            httpx.ReadTimeout("timeout"),
            httpx.Response(503, text="unavailable"),
            httpx.Response(200, text="not JSON"),
        ]
        seen: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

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
            mock.patch.object(
                runner.TokenBucket, "acquire", new_callable=mock.AsyncMock
            ) as acquire,
            mock.patch.object(
                runner.asyncio, "sleep", new_callable=mock.AsyncMock
            ) as sleep,
        ):
            output = Path(tmp) / "scale.jsonl"
            summary = await runner.run("http://localhost", "", 1, 1, 75, output)
            row = json.loads(output.read_text())
        self.assertEqual(len(seen), 4)
        self.assertEqual(acquire.await_count, 4)
        self.assertEqual(
            [call.args[0] for call in sleep.await_args_list], [0.25, 0.5, 1.0]
        )
        self.assertEqual(row["retries"], 3)
        self.assertEqual(row["http_status"], 200)
        self.assertEqual(row["error"], "NonJSONResponse")
        self.assertIsNone(row["input_tokens"])
        self.assertIsNone(summary["input_tokens"])
        self.assertIsNone(summary["output_tokens"])
        self.assertIsNone(summary["total_tokens"])
        self.assertEqual(summary["failed"], 1)

    async def test_transient_http_exhaustion_and_non_retryable_response(self) -> None:
        for status, expected_calls in (
            (429, 4),
            (502, 4),
            (503, 4),
            (504, 4),
            (400, 1),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                calls = []

                def handler(
                    request: httpx.Request, calls=calls, status=status
                ) -> httpx.Response:
                    calls.append(request)
                    return httpx.Response(status, json={})

                original = httpx.AsyncClient
                with (
                    mock.patch.object(
                        runner.httpx,
                        "AsyncClient",
                        side_effect=lambda original=original, handler=handler, **kw: (
                            original(transport=httpx.MockTransport(handler), **kw)
                        ),
                    ),
                    mock.patch.object(
                        runner.TokenBucket, "acquire", new_callable=mock.AsyncMock
                    ),
                    mock.patch.object(
                        runner.asyncio, "sleep", new_callable=mock.AsyncMock
                    ),
                ):
                    output = Path(tmp) / "scale.jsonl"
                    summary = await runner.run("http://localhost", "", 1, 1, 75, output)
                    row = json.loads(output.read_text())
                self.assertEqual(len(calls), expected_calls)
                self.assertEqual(row["http_status"], status)
                self.assertEqual(row["retries"], expected_calls - 1)
                self.assertEqual(summary["failed"], 1)
                if status != 400:
                    self.assertEqual(row["error"], f"HTTPStatus{status}")

    async def test_connect_timeout_exhaustion_is_reported(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("connection timed out", request=request)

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
            mock.patch.object(
                runner.TokenBucket, "acquire", new_callable=mock.AsyncMock
            ) as acquire,
            mock.patch.object(runner.asyncio, "sleep", new_callable=mock.AsyncMock),
        ):
            output = Path(tmp) / "scale.jsonl"
            summary = await runner.run("http://localhost", "", 1, 1, 75, output)
            row = json.loads(output.read_text())
        self.assertEqual(acquire.await_count, 4)
        self.assertEqual(row["retries"], 3)
        self.assertEqual(row["error"], "ConnectTimeout")
        self.assertEqual(summary["failed"], 1)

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


class ScaleRunnerCLITests(unittest.TestCase):
    def test_default_and_configured_output_directory(self) -> None:
        for env, directory in (
            ({}, "datasets"),
            ({"DATASET_DIR": "/tmp/custom"}, "/tmp/custom"),
        ):
            with (
                self.subTest(env=env),
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(
                    runner.e2e_probe,
                    "_connection",
                    return_value=("http://localhost", ""),
                ),
                mock.patch.object(
                    runner,
                    "run",
                    new_callable=mock.AsyncMock,
                    return_value={"failed": 0},
                ) as run,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(runner.main(["--token", ""]), 0)
                self.assertEqual(run.await_args.args[5].parent, Path(directory))

    def test_bigquery_load_only_after_success_and_propagates_errors(self) -> None:
        for result, load_error, expected_status, expected_load in (
            ({"requests": 1, "accepted": 1, "failed": 0}, None, 0, "loaded"),
            (
                {"requests": 1, "accepted": 0, "failed": 1},
                None,
                1,
                "skipped_incomplete",
            ),
            (
                {"requests": 0, "accepted": 0, "failed": 0},
                None,
                1,
                "skipped_incomplete",
            ),
            (
                {"requests": 1, "accepted": 1, "failed": 0},
                subprocess.CalledProcessError(1, ["bq"]),
                1,
                "failed",
            ),
        ):
            output = io.StringIO()
            with (
                self.subTest(result=result, load_error=load_error),
                mock.patch.object(runner.shutil, "which", return_value="/usr/bin/bq"),
                mock.patch.object(
                    runner.e2e_probe,
                    "_connection",
                    return_value=("http://localhost", ""),
                ),
                mock.patch.object(
                    runner,
                    "run",
                    new_callable=mock.AsyncMock,
                    return_value=result.copy(),
                ),
                mock.patch.object(
                    runner.subprocess, "run", side_effect=load_error
                ) as load,
                redirect_stdout(output),
                mock.patch("sys.stderr", new_callable=io.StringIO),
            ):
                code = runner.main(
                    [
                        "--agents",
                        "1",
                        "--token",
                        "",
                        "--output",
                        "/tmp/campaign.jsonl",
                        "--bq-table",
                        "project:dataset.table",
                    ]
                )
                self.assertEqual(code, expected_status)
                self.assertEqual(
                    json.loads(output.getvalue())["bq_load_status"], expected_load
                )
                if expected_load == "skipped_incomplete":
                    load.assert_not_called()
                else:
                    self.assertEqual(
                        load.call_args.args[0],
                        [
                            "bq",
                            "load",
                            "--noreplace",
                            "--schema_update_option=ALLOW_FIELD_ADDITION",
                            "--source_format=NEWLINE_DELIMITED_JSON",
                            "--autodetect",
                            "project:dataset.table",
                            "/tmp/campaign.jsonl",
                        ],
                    )
                    self.assertTrue(load.call_args.kwargs["check"])

    def test_missing_bq_fails_before_campaign(self) -> None:
        with (
            mock.patch.object(runner.shutil, "which", return_value=None),
            mock.patch.object(runner, "run", new_callable=mock.AsyncMock) as run,
            mock.patch("sys.stderr", new_callable=io.StringIO) as errors,
        ):
            self.assertEqual(runner.main(["--bq-table", "p:d.t"]), 1)
            run.assert_not_called()
            self.assertIn("bq is required", errors.getvalue())
