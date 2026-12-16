import hashlib
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from v16.governance.adr_manager import ADRManager, TraceabilityLink
from v16.governance.registry import (
    FMEA,
    ChainArtifacts,
    EvidenceReference,
    Registry,
    RegistryEntry,
    RegistryReference,
    render_json,
    render_markdown,
    verify_adr_traceability,
    verify_registry_evidence,
    verify_traceability_chain,
)
from v16.integrity.ledger import ExperimentLedger
from v16.tests.test_adr_manager import synthetic_adr


def entry(
    entry_id: str,
    category: str = "TECHNICAL_REQUIREMENT",
    status: str = "PROPOSED",
    *,
    details: dict[str, object] | None = None,
    evidence: tuple[EvidenceReference, ...] = (),
    references: tuple[RegistryReference, ...] = (),
    fmea: FMEA | None = None,
) -> RegistryEntry:
    return RegistryEntry(
        entry_id,
        category,
        "synthetic_test title",
        "synthetic_test description",
        status,
        details if details is not None else {},
        evidence,
        references,
        fmea,
    )


class GovernanceRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "governance.sqlite3"
        self.registry = Registry(self.database)
        self.digest = hashlib.sha256(b"synthetic_test evidence").hexdigest()

    def write_json(self, name: str, value: dict[str, object]) -> tuple[Path, str]:
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def test_versioned_requirements_slos_iam_and_pinned_references(self) -> None:
        first = self.registry.save(entry("req-1"), expected_revision=0)
        confirmed = entry(
            "req-1",
            status="CONFIRMED",
            evidence=(EvidenceReference("synthetic_test-evidence", self.digest),),
        )
        second = self.registry.save(confirmed, expected_revision=1)
        self.assertEqual(second["previous_sha256"], first["revision_sha256"])
        artifact = self.root / "synthetic_test-evidence"
        artifact.write_bytes(b"synthetic_test evidence")
        matched = verify_registry_evidence(
            self.registry,
            "req-1",
            revision=2,
            ref="synthetic_test-evidence",
            path=artifact,
        )
        self.assertEqual(matched["artifact"]["verification"], "CONTENT_MATCHED")
        self.assertEqual(
            self.registry.get("req-1", revision=1)["payload"]["entry"]["status"],
            "PROPOSED",
        )
        slo = entry(
            "slo-1",
            "SLO",
            "CONFIRMED",
            details={
                "metric": "latency",
                "operator": "LTE",
                "threshold": 100,
                "unit": "ms",
                "window": "5m",
            },
            evidence=(EvidenceReference("synthetic_test-evidence", self.digest),),
            references=(RegistryReference("req-1", 1),),
        )
        record = self.registry.save(slo, expected_revision=0)
        self.assertEqual(record["payload"]["entry"]["references"][0]["revision"], 1)
        self.assertEqual(json.loads(render_json(record)), record)
        self.assertIn("## references", render_markdown(record))
        for category in (
            "IAM_CONSTRAINT",
            "ASSUMPTION",
            "ACCEPTANCE_CRITERION",
            "DISCOVERY_QUESTION",
        ):
            self.registry.save(
                entry(f"synthetic_test-{category}", category), expected_revision=0
            )
        self.assertIn("slo-1", self.registry.ids())
        with self.assertRaises(KeyError):
            self.registry.save(
                replace(
                    slo, entry_id="slo-2", references=(RegistryReference("req-1", 99),)
                ),
                expected_revision=0,
            )
        with self.assertRaisesRegex(ValueError, "category cannot change"):
            self.registry.save(entry("req-1", "ASSUMPTION"), expected_revision=2)

    def test_fmea_and_pending_or_confirmed_evidence(self) -> None:
        pending = self.registry.save(
            entry("risk-1", "RISK", "PENDING_VALIDATION"), expected_revision=0
        )
        self.assertEqual(pending["payload"]["missing_fields"], ["fmea"])
        self.assertIsNone(pending["payload"]["entry"]["fmea"])
        with self.assertRaisesRegex(ValueError, "hashed evidence"):
            self.registry.save(
                entry("risk-1", "RISK", "CONFIRMED", fmea=FMEA(7, 5, 3, 1, 10)),
                expected_revision=1,
            )
        confirmed = entry(
            "risk-1",
            "RISK",
            "CONFIRMED",
            fmea=FMEA(7, 5, 3, 1, 10),
            evidence=(EvidenceReference("synthetic_test-risk", self.digest),),
        )
        result = self.registry.save(confirmed, expected_revision=1)
        self.assertEqual(result["payload"]["entry"]["fmea"]["rpn"], 105)
        self.assertEqual(
            result["payload"]["assurance"],
            "EVIDENCE_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
        )
        with self.assertRaisesRegex(ValueError, "declared scale"):
            self.registry.save(
                replace(confirmed, fmea=FMEA(11, 5, 3, 1, 10)), expected_revision=2
            )
        pending_slo = self.registry.save(
            entry("slo-pending", "SLO"), expected_revision=0
        )
        self.assertIn("threshold", pending_slo["payload"]["missing_fields"])
        with self.assertRaisesRegex(ValueError, "incomplete"):
            self.registry.save(
                entry(
                    "slo-pending",
                    "SLO",
                    "CONFIRMED",
                    evidence=(EvidenceReference("e", self.digest),),
                ),
                expected_revision=1,
            )

    def test_full_chain_matches_pinned_requirement_ledger_and_hashed_documents(
        self,
    ) -> None:
        self.registry.save(
            entry(
                "req-1",
                status="CONFIRMED",
                evidence=(EvidenceReference("synthetic_test-evidence", self.digest),),
            ),
            expected_revision=0,
        )
        dataset = self.root / "synthetic_test.jsonl"
        dataset.write_text('{"synthetic_test":true}\n', encoding="utf-8")
        dataset_sha = hashlib.sha256(dataset.read_bytes()).hexdigest()
        report, _ = self.write_json("synthetic_test-summary.json", {"requests": 1})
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
        ledger.complete("synthetic_test-experiment", dataset, report)
        analysis, analysis_sha = self.write_json(
            "synthetic_test-analysis.json",
            {
                "analysis_ref": "analysis-1",
                "experiment_id": "synthetic_test-experiment",
                "dataset_sha256": dataset_sha,
            },
        )
        evidence, evidence_sha = self.write_json(
            "synthetic_test-evidence.json",
            {
                "evidence_ref": "evidence-1",
                "statistical_analysis_ref": "analysis-1",
                "statistical_analysis_sha256": analysis_sha,
                "decision_id": "synthetic_test-adr",
            },
        )
        review, review_sha = self.write_json(
            "synthetic_test-review.json",
            {
                "peer_review_ref": "review-1",
                "decision_id": "synthetic_test-adr",
                "evidence_ref": "evidence-1",
                "review_status": "REVIEWED",
                "reviewer": "synthetic_test-reviewer",
            },
        )
        link = TraceabilityLink(
            requirement_id="req-1",
            architecture_id="arch-a",
            experiment_id="synthetic_test-experiment",
            dataset_sha256=dataset_sha,
            statistical_analysis_ref="analysis-1",
            evidence_ref="evidence-1",
            decision_id="synthetic_test-adr",
            peer_review_ref="review-1",
            requirement_revision=1,
            statistical_analysis_sha256=analysis_sha,
            evidence_sha256=evidence_sha,
            peer_review_sha256=review_sha,
        )
        manager = ADRManager(self.database)
        manager.save(synthetic_adr(), [link], expected_revision=0)
        self.registry.save(entry("req-1", status="PROPOSED"), expected_revision=1)
        args = {
            "adr_revision": 1,
            "trace_index": 0,
            "ledger_database": ledger_db,
            "dataset": dataset,
            "analysis_artifact": analysis,
            "evidence_artifact": evidence,
            "peer_review_artifact": review,
        }
        verified = verify_traceability_chain(
            self.registry, "synthetic_test-adr", **args
        )
        self.assertEqual(verified["requirement_status"], "CONFIRMED")
        self.assertEqual(
            self.registry.get("req-1")["payload"]["entry"]["status"], "PROPOSED"
        )
        self.assertEqual(verified["adr_approval_status"], "PENDING")
        self.assertEqual(verified["scope"], "ONE_TRACEABILITY_LINK")
        self.assertEqual(verified["unlinked_requirements"], ["req-2"])
        self.assertEqual(
            verified["assurance"],
            "STRUCTURAL_LINKS_AND_CONTENT_HASHES_MATCHED_NOT_AUTHENTICATED",
        )
        artifacts = ChainArtifacts(ledger_db, dataset, analysis, evidence, review)
        with self.assertRaisesRegex(ValueError, "requirements without"):
            verify_adr_traceability(
                self.registry,
                "synthetic_test-adr",
                adr_revision=1,
                artifacts=[artifacts],
            )
        manager.save(
            {**synthetic_adr(), "requirements": ["req-1"]}, [link], expected_revision=1
        )
        complete = verify_adr_traceability(
            self.registry, "synthetic_test-adr", adr_revision=2, artifacts=[artifacts]
        )
        self.assertEqual(
            complete["assurance"],
            "ALL_DECLARED_LINKS_CONTENT_MATCHED_NOT_AUTHENTICATED",
        )
        with self.assertRaisesRegex(ValueError, "Every declared"):
            verify_adr_traceability(
                self.registry, "synthetic_test-adr", adr_revision=2, artifacts=[]
            )
        review_original = review.read_bytes()
        review.write_text('{"synthetic_test":"changed"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify_traceability_chain(self.registry, "synthetic_test-adr", **args)
        review.write_bytes(review_original)
        bad_analysis, bad_sha = self.write_json(
            "synthetic_test-bad-analysis.json",
            {
                "analysis_ref": "analysis-1",
                "experiment_id": "wrong-experiment",
                "dataset_sha256": dataset_sha,
            },
        )
        manager.save(
            synthetic_adr(),
            [replace(link, statistical_analysis_sha256=bad_sha)],
            expected_revision=2,
        )
        with self.assertRaisesRegex(ValueError, "does not match experiment"):
            verify_traceability_chain(
                self.registry,
                "synthetic_test-adr",
                **{**args, "adr_revision": 3, "analysis_artifact": bad_analysis},
            )
