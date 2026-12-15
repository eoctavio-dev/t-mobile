import gzip
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from v16.telemetry.reconciler import main, read_jsonl, reconcile

AS_OF = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
EVENT_TIME = "2026-01-01T00:00:00Z"


def event(
    kind: str,
    signal: str,
    number: int,
    *,
    project: str = "project-a",
    destination: str = "sink-a",
    sampling: str = "KEEP",
    strategy: str | None = None,
    observed_at: str = "2026-01-01T00:00:05Z",
) -> dict[str, object]:
    row: dict[str, object] = {
        "record_type": kind,
        "signal": signal,
        "event_id": f"synthetic_test-{number}",
        "trace_id": f"{number:032x}",
        "span_id": f"{number:016x}",
        "project_id": project,
        "destination": destination,
        "event_time": EVENT_TIME,
    }
    if kind == "expected":
        row["sampling_decision"] = sampling
        if strategy is not None:
            row["logging_strategy"] = strategy
    else:
        row["observed_at"] = observed_at
    return row


class TelemetryReconcilerTests(unittest.TestCase):
    def test_inventory_sampling_duplicates_routing_and_cross_project(self) -> None:
        rows = [
            event("expected", "span", 1, strategy="hybrid_log_views"),
            event("expected", "span", 2, sampling="DROP"),
            event("expected", "span", 3),
            event("expected", "span", 4, sampling="UNKNOWN"),
            event("expected", "log", 5, strategy="hybrid_log_views"),
            event("expected", "log", 6, strategy="hybrid_log_views"),
            event("observed", "span", 1),
            event("observed", "span", 1, observed_at="2026-01-01T00:00:08Z"),
            event("observed", "span", 1, project="project-b"),
            event("observed", "log", 5, destination="wrong-sink"),
            {**event("observed", "log", 6), "span_id": f"{7:016x}"},
        ]
        result = reconcile(
            rows, as_of=AS_OF, window_seconds=10, inventory_complete=True
        )
        self.assertEqual(result["span_loss_rate"]["expected_keep_mature"], 2)
        self.assertEqual(result["span_loss_rate"]["rate"], 0.5)
        self.assertEqual(result["span_loss_rate"]["intentional_drop"], 1)
        self.assertEqual(result["span_loss_rate"]["unknown_sampling"], 1)
        self.assertEqual(result["log_loss_rate"]["rate"], 0.5)
        self.assertEqual(result["trace_completeness"]["rate"], 0.5)
        self.assertEqual(result["event_duplication_rate"]["duplicates"], 1)
        self.assertEqual(result["event_duplication_rate"]["rate"], 0.2)
        self.assertEqual(result["correlation_integrity"]["log_context_rate"], 0)
        self.assertAlmostEqual(result["routing_accuracy"]["rate"], 2 / 3)
        self.assertEqual(result["cross_project_isolation"]["unexpected_projects"], 1)
        self.assertEqual(result["ingestion_latency_ms"]["mean_ms"], 5000)
        unverified = reconcile(rows, as_of=AS_OF, window_seconds=10)
        self.assertIsNone(unverified["span_loss_rate"]["rate"])
        self.assertIsNone(unverified["trace_completeness"]["rate"])
        self.assertIsNone(unverified["routing_accuracy"]["rate"])
        self.assertIsNone(unverified["cross_project_isolation"]["unexpected_projects"])

    def test_correct_route_does_not_hide_unexpected_additional_destination(
        self,
    ) -> None:
        rows = [
            event("expected", "span", 1, strategy="hybrid_log_views"),
            event("observed", "span", 1),
            event("observed", "span", 1, destination="unexpected-sink"),
        ]
        result = reconcile(
            rows, as_of=AS_OF, window_seconds=10, inventory_complete=True
        )
        self.assertEqual(result["routing_accuracy"]["observations"], 2)
        self.assertEqual(result["routing_accuracy"]["rate"], 0.5)
        self.assertEqual(result["event_duplication_rate"]["duplicates"], 0)

    def test_declared_drop_with_observation_is_not_counted_as_dropped(self) -> None:
        rows = [
            event("expected", "span", 1, sampling="DROP"),
            event("observed", "span", 1),
        ]
        result = reconcile(
            rows, as_of=AS_OF, window_seconds=10, inventory_complete=True
        )
        self.assertEqual(result["span_loss_rate"]["sampling_drop_decisions"], 1)
        self.assertEqual(result["span_loss_rate"]["intentional_drop"], 0)
        self.assertEqual(result["span_loss_rate"]["dropped_but_observed"], 1)
        self.assertIsNone(
            reconcile(rows, as_of=AS_OF, window_seconds=10)["span_loss_rate"][
                "intentional_drop"
            ]
        )

    def test_unavailable_fields_and_sampling_are_not_invented(self) -> None:
        unknown = event("expected", "span", 1, sampling="UNKNOWN")
        unknown["sampling_decision"] = None
        unknown["otel_strategy"] = "partial_otel"
        pending = event("expected", "span", 2)
        pending["event_time"] = "2026-01-01T00:00:55Z"
        rows = [
            unknown,
            pending,
            {"client_trace_id": "synthetic_test", "correlated": True},
            {"client_trace_id": "synthetic_test"},
            {"trace_propagated": False},
        ]
        result = reconcile(
            rows, as_of=AS_OF, window_seconds=10, inventory_complete=True
        )
        self.assertEqual(result["span_loss_rate"]["intentional_drop"], 0)
        self.assertEqual(result["span_loss_rate"]["unknown_sampling"], 1)
        self.assertEqual(result["span_loss_rate"]["pending_window"], 1)
        self.assertIsNone(result["span_loss_rate"]["rate"])
        self.assertIsNone(result["collector_saturation"]["max_utilization_rho"])
        self.assertIsNone(result["telemetry_overhead"]["mean_delta_ms"])
        request = result["correlation_integrity"]["request_observations_by_source"]
        self.assertEqual(request["scale_runner"]["rows"], 2)
        self.assertEqual(request["scale_runner"]["observed"], 1)
        self.assertEqual(request["benchmark"]["rate"], 0)

    def test_collector_resets_paired_overhead_and_recovery(self) -> None:
        rows = [
            {
                "record_type": "collector_snapshot",
                "collector_id": "collector-a",
                "observed_at": time,
                "accepted_spans_total": count,
                "utilization_rho": rho,
            }
            for time, count, rho in (
                ("2026-01-01T00:00:00Z", 10, 0.8),
                ("2026-01-01T00:00:10Z", 30, 0.9),
                ("2026-01-01T00:00:20Z", 5, 0.5),
            )
        ]
        rows += [
            {
                "record_type": "overhead_pair",
                "pair_id": "synthetic_test",
                "matched_conditions": {"workload": "synthetic_test"},
                "observed_at": "2026-01-01T00:00:20Z",
                "baseline_latency_ms": 100,
                "instrumented_latency_ms": 110,
            },
            {
                "record_type": "recovery",
                "incident_id": "synthetic_test",
                "incident_started_at": "2026-01-01T00:00:10Z",
                "recovered_at": "2026-01-01T00:00:15Z",
            },
        ]
        result = reconcile(rows, as_of=AS_OF, window_seconds=10)
        collector = result["collector_throughput"]["per_collector"][0]
        self.assertEqual(collector["spans_per_second"], 2)
        self.assertEqual(collector["counter_resets_skipped"], 1)
        self.assertEqual(result["collector_saturation"]["above_threshold"], 1)
        self.assertEqual(result["telemetry_overhead"]["mean_relative_pct"], 10)
        self.assertEqual(result["recovery_time_s"]["mean_s"], 5)

    def test_late_arrival_and_log_id_collision_are_not_loss_or_isolation(self) -> None:
        expected = event("expected", "span", 1)
        late = event("observed", "span", 1, observed_at="2026-01-01T00:00:30Z")
        log_expected = event("expected", "log", 2)
        log_other = {
            **event("observed", "log", 2, project="project-b"),
            "trace_id": f"{3:032x}",
        }
        result = reconcile(
            [expected, late, log_expected, log_other],
            as_of=AS_OF,
            window_seconds=10,
            inventory_complete=True,
        )
        self.assertEqual(result["span_loss_rate"]["rate"], 0)
        self.assertEqual(result["span_loss_rate"]["late_observed"], 1)
        self.assertEqual(result["cross_project_isolation"]["unexpected_projects"], 0)
        self.assertEqual(
            result["cross_project_isolation"]["known_identity_project_observations"], 1
        )

    def test_gzip_plain_input_and_invalid_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plain = root / "synthetic_test.jsonl"
            compressed = root / "synthetic_test.jsonl.gz"
            plain.write_text(
                json.dumps(event("expected", "span", 1)) + "\n", encoding="utf-8"
            )
            with gzip.open(compressed, "wt", encoding="utf-8") as output:
                output.write(json.dumps(event("observed", "span", 1)) + "\n")
            original = plain.read_bytes(), compressed.read_bytes()
            result = reconcile(
                read_jsonl([plain, compressed]),
                as_of=AS_OF,
                window_seconds=10,
                inventory_complete=True,
            )
            self.assertEqual(result["trace_completeness"]["rate"], 1)
            self.assertEqual((plain.read_bytes(), compressed.read_bytes()), original)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = main(
                    [
                        str(plain),
                        str(compressed),
                        "--as-of",
                        "2026-01-01T00:01:00Z",
                        "--window-seconds",
                        "10",
                        "--inventory-complete",
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(
                json.loads(stdout.getvalue())["trace_completeness"]["rate"], 1
            )
            plain.write_text('{"record_type": NaN}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid JSON"):
                list(read_jsonl([plain]))
        with self.assertRaisesRegex(ValueError, "trace_id"):
            reconcile(
                [{**event("expected", "span", 1), "trace_id": "0" * 32}],
                as_of=AS_OF,
                window_seconds=10,
            )
        with self.assertRaisesRegex(ValueError, "Duplicate expected"):
            reconcile(
                [event("expected", "span", 1)] * 2, as_of=AS_OF, window_seconds=10
            )
        observed = event("observed", "span", 1)
        observed["event_time"] = "2026-01-01T00:00:01Z"
        with self.assertRaisesRegex(ValueError, "event_time disagree"):
            reconcile(
                [event("expected", "span", 1), observed],
                as_of=AS_OF,
                window_seconds=10,
            )
