import os
import subprocess
import unittest
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, mock

import httpx

from app.fault_injector import FAULT_TYPES, FaultInjectionController
from app.main import app
from app.traffic_shapes import TrafficState


class FaultEndpointTests(IsolatedAsyncioTestCase):
    async def test_fault_injection_gate_and_perimeter_rejection(self) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            request = {
                "agent_id": "agent-support-0001",
                "prompt": "invoice",
            }
            headers = {"x-lab-fault-type": "ARMOR_FALSE_POSITIVE_403"}
            with mock.patch.dict(os.environ, {"FAULT_INJECTION_ENABLED": "0"}):
                response = await client.post(
                    "/gateway/v1/invoke", json=request, headers=headers
                )
            self.assertEqual(response.status_code, 400)
            with mock.patch.dict("os.environ", {"FAULT_INJECTION_ENABLED": "1"}):
                response = await client.post(
                    "/gateway/v1/invoke", json=request, headers=headers
                )
            self.assertEqual(response.status_code, 403)
            body = response.json()
            self.assertEqual(body["armor_verdict"], "BLOCKED")
            self.assertIsNone(body["telemetry_debug"].get("agent_trace_id"))
            self.assertEqual(len(body["span_id"]), 16)

    async def test_mcp_upstream_failure_returns_http_500(self) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            with mock.patch.dict("os.environ", {"FAULT_INJECTION_ENABLED": "1"}):
                response = await client.post(
                    "/gateway/v1/invoke",
                    json={"agent_id": "agent-support-0001", "prompt": "invoice"},
                    headers={"x-lab-fault-type": "MCP_UPSTREAM_500"},
                )
        self.assertEqual(response.status_code, 500)

    async def test_legacy_fault_headers_respect_gate_and_cannot_combine(self) -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            request = {"agent_id": "agent-support-0001", "prompt": "invoice"}
            headers = {"x-fault-mode": "stochastic_seed", "x-fault-rate": "1"}
            with mock.patch.dict(os.environ, {"FAULT_INJECTION_ENABLED": "0"}):
                response = await client.post(
                    "/gateway/v1/invoke", json=request, headers=headers
                )
            self.assertEqual(response.status_code, 400)
            with mock.patch.dict(os.environ, {"FAULT_INJECTION_ENABLED": "1"}):
                response = await client.post(
                    "/gateway/v1/invoke",
                    json=request,
                    headers={**headers, "x-lab-fault-type": "MCP_UPSTREAM_500"},
                )
            self.assertEqual(response.status_code, 400)


class TestFaultInjectorAndForensics(unittest.TestCase):
    def test_deterministic_cutover_phases(self) -> None:
        ctrl = FaultInjectionController(
            mode="deterministic_cutover",
            fault_rate=1.0,
            cutover_start_s=10.0,
            cutover_end_s=20.0,
            recovery_tau_s=5.0,
            seed=42,
        )
        pre = ctrl.evaluate(elapsed_s=5.0, req_seq=1)
        self.assertEqual(pre.phase, "1_PRE_FAULT")
        self.assertEqual(pre.active_fault, "NONE")
        self.assertEqual(pre.effective_fault_prob, 0.0)

        inj = ctrl.evaluate(elapsed_s=15.0, req_seq=2)
        self.assertEqual(inj.phase, "2_FAULT_INJECTION")
        self.assertIn(inj.active_fault, FAULT_TYPES)
        self.assertEqual(inj.effective_fault_prob, 1.0)

        rec = ctrl.evaluate(elapsed_s=25.0, req_seq=3)
        self.assertEqual(rec.phase, "3_RECOVERY")
        self.assertLess(rec.effective_fault_prob, 1.0)
        self.assertGreater(rec.effective_fault_prob, 0.0)

    def test_stochastic_seed_reproducibility(self) -> None:
        c1 = FaultInjectionController(mode="stochastic_seed", fault_rate=0.6, seed=42)
        c2 = FaultInjectionController(mode="stochastic_seed", fault_rate=0.6, seed=42)
        c3 = FaultInjectionController(mode="stochastic_seed", fault_rate=0.6, seed=99)

        d1 = [c1.evaluate(elapsed_s=35.0, req_seq=i).active_fault for i in range(15)]
        d2 = [c2.evaluate(elapsed_s=35.0, req_seq=i).active_fault for i in range(15)]
        d3 = [c3.evaluate(elapsed_s=35.0, req_seq=i).active_fault for i in range(15)]

        self.assertEqual(d1, d2)
        self.assertNotEqual(d1, d3)

    def test_load_coupled_amplification_and_signatures(self) -> None:
        ctrl = FaultInjectionController(
            mode="load_coupled",
            fault_rate=0.2,
            burst_sensitivity=0.65,
            fault_types=[
                "ARMOR_FALSE_POSITIVE_403",
                "MCP_UPSTREAM_500",
                "AGENT_COLD_START_DELAY",
            ],
            seed=42,
        )
        state_calm = TrafficState(
            rps_multiplier=1.0,
            attack_ratio=0.02,
            force_otel_drift=False,
            phase="steady",
        )
        d_calm = ctrl.evaluate(elapsed_s=35.0, req_seq=1, traffic_state=state_calm)

        state_surge = TrafficState(
            rps_multiplier=2.5, attack_ratio=0.02, force_otel_drift=False, phase="surge"
        )
        d_surge = ctrl.evaluate(elapsed_s=35.0, req_seq=1, traffic_state=state_surge)

        self.assertGreater(d_surge.effective_fault_prob, d_calm.effective_fault_prob)

    def test_memory_limiter_drop_when_rho_high(self) -> None:
        ctrl = FaultInjectionController(
            mode="stochastic_seed",
            fault_rate=1.0,
            fault_types=["OTEL_MEMORY_LIMITER_DROP"],
            seed=42,
        )
        d = ctrl.evaluate(elapsed_s=35.0, req_seq=1, utilization_rho=0.90)
        self.assertEqual(d.active_fault, "OTEL_MEMORY_LIMITER_DROP")
        self.assertTrue(d.drop_otel_spans)

    def test_shell_scripts_syntax(self) -> None:
        root = Path(__file__).resolve().parents[1]
        scripts = [
            root / "scripts" / "run_campaign_persistent.sh",
            root / "scripts" / "run_exponential_campaigns.sh",
        ]
        for script in scripts:
            if script.exists():
                res = subprocess.run(
                    ["bash", "-n", str(script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    res.returncode, 0, f"Syntax error in {script}: {res.stderr}"
                )
