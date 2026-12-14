import gzip
import json
import tempfile
import unittest
from pathlib import Path

from scripts.analyze_stage_forensics import analyze


class StageForensicsTests(unittest.TestCase):
    def test_statistics_covariance_saturation_pareto_and_reference(self) -> None:
        rows = []
        for index in range(12):
            rows.append(
                {
                    "logging_strategy": "centralized_sinks",
                    "otel_strategy": "w3c_full_otel",
                    "traffic_shape": "uniform_steady",
                    "fault_phase": (
                        "1_PRE_FAULT" if index < 4 else "2_FAULT_INJECTION"
                    ),
                    "gateway_armor_ms": float(index + 1),
                    "agent_orch_ms": float(index + 2),
                    "mcp_tool_ms": float(index + 3),
                    "otel_collector_ms": float(index + 4),
                    "latency_ms": float(index + 10),
                    "utilization_rho": 0.9 if index == 8 else 0.5,
                    "otel_dropped_spans": 1 if index == 8 else 0,
                    "client_trace_id": "a" * 32,
                    "agent_trace_id": "a" * 32,
                    "mcp_trace_id": "a" * 32,
                    "total_cost_usd_1m": 2.0,
                    "auditable_goodput_rps": 4.0,
                }
            )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "campaign.jsonl.gz"
            with gzip.open(path, "wt", encoding="utf-8") as file:
                for row in rows:
                    file.write(json.dumps(row) + "\n")
            report = analyze([path], path)
        self.assertEqual(report["rows"], 12)
        self.assertEqual(
            report["saturation_and_trace_continuity"]["first_drop_utilization_rho"],
            0.9,
        )
        self.assertEqual(len(report["pareto_frontier"]), 1)
        self.assertEqual(report["pareto_frontier"][0]["cost_per_auditable_rps"], 0.5)
        self.assertEqual(report["digital_twin_fidelity"]["kde_overlap_pct"], 100.0)
        self.assertEqual(
            report["digital_twin_fidelity"]["covariance_frobenius_cosine_pct"],
            100.0,
        )
        for group in report["groups"]:
            decomposition = group["variance_decomposition"]
            if decomposition["total_latency_variance"] is not None:
                self.assertAlmostEqual(
                    sum(decomposition["stage_variance_contribution_pct"].values()),
                    100.0,
                )
