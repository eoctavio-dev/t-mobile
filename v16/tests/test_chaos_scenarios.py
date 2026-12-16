import json
import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from v16.chaos.scenarios import (
    SANDBOX,
    SCENARIOS,
    RecoveryEvidence,
    TelemetryEvidence,
    Window,
    analyze_impact,
    plan_scenario,
    summarize_recoveries,
)
from v16.telemetry.reconciler import reconcile

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def instant(seconds: int) -> datetime:
    return EPOCH + timedelta(seconds=seconds)


def telemetry(
    start: int, end: int, *, missing: bool, complete: bool = True
) -> TelemetryEvidence:
    event_time = instant(start + 1).isoformat()
    common = {
        "signal": "span",
        "event_id": "synthetic_test",
        "trace_id": f"{1:032x}",
        "span_id": f"{1:016x}",
        "project_id": "synthetic_test",
        "destination": "synthetic_test",
        "event_time": event_time,
    }
    records = [{**common, "record_type": "expected", "sampling_decision": "KEEP"}]
    log = {**common, "signal": "log", "event_id": "synthetic_test-log"}
    records.append({**log, "record_type": "expected", "sampling_decision": "KEEP"})
    if not missing:
        records.append(
            {
                **common,
                "record_type": "observed",
                "observed_at": instant(start + 2).isoformat(),
            }
        )
        records.append(
            {
                **log,
                "record_type": "observed",
                "observed_at": instant(start + 2).isoformat(),
            }
        )
    report = reconcile(
        records,
        as_of=instant(end + 5),
        window_seconds=5,
        inventory_complete=complete,
    )
    return TelemetryEvidence(report, instant(start), instant(end), "synthetic_test")


def windows() -> list[Window]:
    return [
        Window(
            "baseline",
            instant(0),
            instant(10),
            100,
            95,
            100,
            "synthetic_test",
            telemetry(0, 10, missing=False),
        ),
        Window(
            "fault",
            instant(10),
            instant(20),
            100,
            80,
            160,
            "synthetic_test",
            telemetry(10, 20, missing=True),
        ),
        Window("recovery", instant(20), instant(40), 100, 95, 105, "synthetic_test"),
    ]


class SandboxResilienceTests(unittest.TestCase):
    def test_sandbox_guard_and_allowlisted_scenarios_do_not_execute_faults(
        self,
    ) -> None:
        with (
            patch.dict(os.environ, {"ENVIRONMENT": "production"}),
            self.assertRaises(PermissionError),
        ):
            plan_scenario("cpu_saturation", project=SANDBOX)
        with patch.dict(os.environ, {"ENVIRONMENT": SANDBOX}):
            for name in SCENARIOS:
                self.assertFalse(
                    plan_scenario(name, project=SANDBOX)["execution_enabled"]
                )
            with self.assertRaises(PermissionError):
                plan_scenario("cpu_saturation", project="other-project")
            with self.assertRaisesRegex(ValueError, "Unknown"):
                plan_scenario("unknown", project=SANDBOX)

    def test_observed_impact_and_mttr_exclude_unrecovered_incidents(self) -> None:
        with patch.dict(os.environ, {"ENVIRONMENT": SANDBOX}):
            first = analyze_impact(
                "collector_unavailable",
                windows(),
                project=SANDBOX,
                execution_id="synthetic_test-1",
                incident_id="incident-1",
                recovery=RecoveryEvidence(
                    "incident-1", instant(25), "synthetic_test", "synthetic_test"
                ),
            )
            self.assertAlmostEqual(
                first["impact"]["acceptance_rate_fault_minus_baseline"], -0.15
            )
            self.assertEqual(first["impact"]["p95_ms_fault_minus_baseline"], 60)
            self.assertEqual(
                first["impact"]["unmatched_span_rate_fault_minus_baseline"], 1
            )
            self.assertEqual(
                first["impact"]["unmatched_log_rate_fault_minus_baseline"], 1
            )
            self.assertEqual(first["recovery"]["recovery_time_s"], 15)
            json.dumps(first, allow_nan=False)
            second = analyze_impact(
                "collector_unavailable",
                windows(),
                project=SANDBOX,
                execution_id="synthetic_test-2",
                incident_id="incident-2",
                recovery=RecoveryEvidence(
                    "incident-2", instant(35), "synthetic_test", "synthetic_test"
                ),
            )
            unrecovered = analyze_impact(
                "collector_unavailable",
                windows(),
                project=SANDBOX,
                execution_id="synthetic_test-3",
                incident_id="incident-3",
            )
            summary = summarize_recoveries(
                [first, second, unrecovered], project=SANDBOX
            )
            self.assertEqual(summary["mttr_s"], 20)
            self.assertEqual(summary["unobserved_recoveries"], 1)
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                summarize_recoveries([first, first], project=SANDBOX)
            tampered = {
                **first,
                "recovery": {**first["recovery"], "recovery_time_s": 1},
            }
            with self.assertRaisesRegex(ValueError, "inconsistent with phase"):
                summarize_recoveries([tampered], project=SANDBOX)

    def test_incomplete_telemetry_and_unobserved_recovery_stay_unknown(self) -> None:
        values = windows()
        values[1] = replace(
            values[1], telemetry=telemetry(10, 20, missing=True, complete=False)
        )
        with patch.dict(os.environ, {"ENVIRONMENT": SANDBOX}):
            result = analyze_impact(
                "queue_overflow",
                values,
                project=SANDBOX,
                execution_id="synthetic_test",
                incident_id="incident-1",
            )
            self.assertEqual(
                result["phases"][1]["telemetry"]["status"], "INCOMPLETE_INVENTORY"
            )
            self.assertIsNone(
                result["impact"]["unmatched_span_rate_fault_minus_baseline"]
            )
            self.assertIsNone(result["recovery"]["recovery_time_s"])
            self.assertIsNone(summarize_recoveries([result], project=SANDBOX)["mttr_s"])
            values[0] = replace(values[0], requests=0, accepted=0)
            no_requests = analyze_impact(
                "queue_overflow",
                values,
                project=SANDBOX,
                execution_id="synthetic_test-empty",
                incident_id="incident-empty",
            )
            self.assertIsNone(
                no_requests["impact"]["acceptance_rate_fault_minus_baseline"]
            )

    def test_rejects_mismatched_evidence_and_unclosed_recovery(self) -> None:
        values = windows()
        with patch.dict(os.environ, {"ENVIRONMENT": SANDBOX}):
            invalid = replace(
                values[1], telemetry=replace(values[1].telemetry, started_at=instant(9))
            )
            with self.assertRaisesRegex(ValueError, "interval"):
                analyze_impact(
                    "queue_overflow",
                    [values[0], invalid],
                    project=SANDBOX,
                    execution_id="synthetic_test",
                    incident_id="incident-1",
                )
            with self.assertRaisesRegex(ValueError, "within the recovery"):
                analyze_impact(
                    "queue_overflow",
                    values,
                    project=SANDBOX,
                    execution_id="synthetic_test",
                    incident_id="incident-1",
                    recovery=RecoveryEvidence(
                        "incident-1", instant(50), "synthetic_test", "synthetic_test"
                    ),
                )
            with self.assertRaisesRegex(ValueError, "same incident"):
                analyze_impact(
                    "queue_overflow",
                    values,
                    project=SANDBOX,
                    execution_id="synthetic_test",
                    incident_id="incident-1",
                    recovery=RecoveryEvidence(
                        "incident-2", instant(25), "synthetic_test", "synthetic_test"
                    ),
                )
