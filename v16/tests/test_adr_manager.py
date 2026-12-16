import hashlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from v16.governance.adr_manager import (
    ADR_FIELDS,
    ADRManager,
    TraceabilityLink,
    render_json,
    render_markdown,
    verify_experiment_link,
    verify_local_artifact,
)
from v16.integrity.ledger import ExperimentLedger


def synthetic_adr() -> dict[str, object]:
    return {
        "decision_id": "synthetic_test-adr",
        "problem_statement": "synthetic_test problem",
        "requirements": ["req-1", "req-2"],
        "constraints": ["synthetic_test constraint"],
        "assumptions": [],
        "architectural_alternatives": ["arch-a", "arch-b"],
        "evaluation_criteria": ["synthetic_test criterion"],
        "mathematical_models": [],
        "experimental_evidence": ["evidence-1", "evidence-2"],
        "statistical_confidence": "synthetic_test confidence",
        "risks": [],
        "trade_offs": ["synthetic_test trade-off"],
        "selected_architecture": "arch-a",
        "rejected_alternatives": ["arch-b"],
        "limitations": ["synthetic_test limitation"],
        "review_status": "PENDING",
        "approval_status": "PENDING",
        "rollback_strategy": "synthetic_test rollback",
        "revalidation_criteria": ["synthetic_test revalidation"],
    }


def link(requirement: str, evidence: str, digest: str) -> TraceabilityLink:
    return TraceabilityLink(
        requirement_id=requirement,
        architecture_id="arch-a",
        experiment_id="synthetic_test-experiment",
        dataset_sha256=digest,
        statistical_analysis_ref="synthetic_test-analysis",
        evidence_ref=evidence,
        decision_id="synthetic_test-adr",
        peer_review_ref=None,
    )


class ADRManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "governance.sqlite3"
        self.manager = ADRManager(self.database)
        self.dataset = self.root / "synthetic_test.jsonl"
        self.dataset.write_text('{"synthetic_test":true}\n', encoding="utf-8")
        self.digest = hashlib.sha256(self.dataset.read_bytes()).hexdigest()

    def test_versioned_adr_renders_all_fields_and_keeps_old_revisions(self) -> None:
        adr = synthetic_adr()
        adr["problem_statement"] = "synthetic_test ```\n<script>unsafe</script>"
        first = self.manager.save(
            adr, [link("req-1", "evidence-1", self.digest)], expected_revision=0
        )
        self.assertEqual(
            first["payload"]["unlinked_requirements_for_selected_architecture"],
            ["req-2"],
        )
        self.assertEqual(
            first["payload"]["assurance"],
            "REFERENCES_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
        )
        second = self.manager.save(
            {**adr, "review_status": "IN_REVIEW"},
            [link("req-1", "evidence-1", self.digest)],
            expected_revision=1,
        )
        self.assertEqual(second["previous_sha256"], first["revision_sha256"])
        self.assertEqual(self.manager.get("synthetic_test-adr", revision=1), first)
        self.assertEqual(self.manager.get("synthetic_test-adr"), second)
        self.assertEqual(json.loads(render_json(second)), second)
        markdown = render_markdown(second)
        for field in ADR_FIELDS:
            self.assertIn(f"## {field}\n", markdown)
        self.assertIn("````json", markdown)
        self.assertIn("## traceability", markdown)
        with self.assertRaisesRegex(ValueError, "Stale revision"):
            self.manager.save(adr, [], expected_revision=0)

    def test_approval_requires_all_links_and_declared_peer_review(self) -> None:
        adr = {
            **synthetic_adr(),
            "review_status": "REVIEWED",
            "approval_status": "APPROVED",
        }
        first = link("req-1", "evidence-1", self.digest)
        second = link("req-2", "evidence-2", self.digest)
        with self.assertRaisesRegex(ValueError, "every requirement"):
            self.manager.save(adr, [first], expected_revision=0)
        with self.assertRaisesRegex(ValueError, "peer review"):
            self.manager.save(adr, [first, second], expected_revision=0)
        record = self.manager.save(
            adr,
            [
                replace(first, peer_review_ref="review-1"),
                replace(second, peer_review_ref="review-2"),
            ],
            expected_revision=0,
        )
        self.assertEqual(record["payload"]["adr"]["approval_status"], "APPROVED")
        self.assertEqual(
            record["payload"]["assurance"],
            "REFERENCES_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
        )
        with self.assertRaisesRegex(ValueError, "19 required"):
            self.manager.save(
                {key: value for key, value in adr.items() if key != "risks"},
                [],
                expected_revision=1,
            )

    def test_experiment_ledger_and_dataset_are_verified_without_writes(self) -> None:
        ledger_db = self.root / "ledger.sqlite3"
        ledger = ExperimentLedger(ledger_db, self.root / "ledger.jsonl")
        ledger.create(
            campaign_id="synthetic_test",
            experiment_id="synthetic_test-experiment",
            architecture_id="arch-a",
            scenario_id="synthetic_test",
            seed_id="1",
            config={},
            dependency_versions={},
        )
        ledger.start("synthetic_test-experiment")
        report = self.root / "synthetic_test-summary.json"
        report.write_text('{"requests":1}', encoding="utf-8")
        ledger.complete("synthetic_test-experiment", self.dataset, report)
        evidence = link("req-1", "evidence-1", self.digest)
        before = self.dataset.read_bytes()
        verified = verify_experiment_link(
            evidence, ledger_database=ledger_db, dataset=self.dataset
        )
        self.assertEqual(verified["verification"], "DATASET_AND_LEDGER_MATCHED")
        self.assertIn("peer_review", verified["not_verified"])
        self.assertEqual(self.dataset.read_bytes(), before)
        self.assertEqual(
            verify_local_artifact(self.dataset, self.digest)["verification"],
            "CONTENT_MATCHED",
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_local_artifact(self.dataset, "0" * 64)
        with self.assertRaisesRegex(ValueError, "does not match"):
            verify_experiment_link(
                replace(evidence, architecture_id="arch-b"),
                ledger_database=ledger_db,
                dataset=self.dataset,
            )

    def test_detects_tampered_history_and_refuses_new_revision(self) -> None:
        self.manager.save(synthetic_adr(), [], expected_revision=0)
        with sqlite3.connect(self.database) as connection:
            connection.execute(
                "UPDATE governance_revisions SET payload_json='{}' WHERE kind='adr'"
            )
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.manager.history("synthetic_test-adr")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.manager.save(synthetic_adr(), [], expected_revision=1)

    def test_concurrent_stale_writes_do_not_replace_history(self) -> None:
        def append() -> str:
            try:
                ADRManager(self.database).save(synthetic_adr(), [], expected_revision=0)
            except ValueError as error:
                return str(error)
            return "saved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: append(), range(2)))
        self.assertEqual(results.count("saved"), 1)
        self.assertTrue(any("Stale revision" in item for item in results))
        self.assertEqual(len(self.manager.history("synthetic_test-adr")), 1)

    def test_traceability_rejects_malformed_or_conflicting_links(self) -> None:
        adr = synthetic_adr()
        valid = link("req-1", "evidence-1", self.digest)
        for invalid, message in (
            (replace(valid, dataset_sha256="ABC"), "SHA-256"),
            (replace(valid, requirement_id="unknown"), "does not match"),
            (replace(valid, decision_id="other"), "does not match"),
            (replace(valid, evidence_ref="unknown"), "does not match"),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValueError, message),
            ):
                self.manager.save(adr, [invalid], expected_revision=0)
        with self.assertRaisesRegex(ValueError, "Duplicate traceability"):
            self.manager.save(adr, [valid, valid], expected_revision=0)
