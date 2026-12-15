import json
import tempfile
import unittest
from pathlib import Path

from v16.integrity.backfill_ledger import backfill
from v16.integrity.ledger import ExperimentLedger


class LedgerTests(unittest.TestCase):
    def test_completion_requires_verified_artifacts_and_duplicates_are_idempotent(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            fields = {
                "campaign_id": "campaign",
                "architecture_id": "arch",
                "scenario_id": "scenario",
                "seed_id": "42",
                "config": {"agents": 2},
                "dependency_versions": {},
            }
            self.assertEqual(ledger.create(experiment_id="first", **fields), "first")
            self.assertEqual(ledger.create(experiment_id="second", **fields), "first")
            with self.assertRaisesRegex(ValueError, "conflicting metadata"):
                ledger.create(experiment_id="third", git_commit_sha="other", **fields)
            ledger.start("first")
            ledger.checkpoint("first", {"cursor": 1})
            self.assertEqual(
                json.loads(ledger.get("first")["checkpoint_state"]), {"cursor": 1}
            )
            dataset = root / "synthetic_test.jsonl"
            report = root / "synthetic_test.json"
            dataset.write_text('{"value":1}\n', encoding="utf-8")
            report.write_text('{"requests":2}', encoding="utf-8")
            with self.assertRaises(ValueError):
                ledger.complete("first", dataset, report)
            self.assertEqual(ledger.get("first")["status"], "RUNNING")
            report.write_text('{"requests":1}', encoding="utf-8")
            ledger.complete("first", dataset, report)
            record = ledger.get("first")
            self.assertEqual(record["status"], "COMPLETED")
            self.assertEqual(len(record["dataset_sha256"]), 64)
            self.assertEqual(len(record["report_sha256"]), 64)
            self.assertEqual(len(ledger.backup.read_text().splitlines()), 4)

    def test_backup_catches_up_after_interruption(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            ledger.create(
                campaign_id="c",
                experiment_id="e",
                architecture_id="a",
                scenario_id="s",
                seed_id="1",
                config={},
                dependency_versions={},
            )
            ledger.start("e")
            lines = ledger.backup.read_text(encoding="utf-8").splitlines()
            ledger.backup.write_text(lines[0] + "\n", encoding="utf-8")
            reopened = ExperimentLedger(ledger.database, ledger.backup)
            reopened.sync_backup()
            events = [
                json.loads(line)
                for line in ledger.backup.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual([event["event_id"] for event in events], [1, 2])
            self.assertEqual(events[-1]["experiment"]["status"], "RUNNING")
            events[0]["experiment"]["status"] = "ALTERED"
            ledger.backup.write_text(
                "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "diverges"):
                reopened.sync_backup()

    def test_backfill_uses_embedded_seed_and_never_claims_verified_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            report = root / "summary_idSeed_011101.json"
            contents = '{"idSeed":"101","requests":3,"traffic_shape":"steady"}'
            report.write_text(contents, encoding="utf-8")
            ids = backfill(ledger, [report])
            self.assertEqual(backfill(ledger, [report]), ids)
            record = ledger.get(ids[0])
            self.assertEqual(record["seed_id"], "101")
            self.assertEqual(record["status"], "HISTORICAL_UNVERIFIED")
            self.assertIsNone(record["dataset_sha256"])
            self.assertEqual(report.read_text(encoding="utf-8"), contents)
