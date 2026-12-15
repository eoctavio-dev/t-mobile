import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from v16.integrity.artifacts import validate_artifacts


class ArtifactValidationTests(unittest.TestCase):
    def test_valid_compressed_campaign_is_hashed_without_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "synthetic_test.jsonl.gz"
            report = root / "synthetic_test.json"
            with gzip.open(dataset, "wt", encoding="utf-8") as output:
                output.write('{"request": 1}\n{"request": 2}\n')
            report.write_text(json.dumps({"requests": 2}), encoding="utf-8")
            dataset_bytes, report_bytes = dataset.read_bytes(), report.read_bytes()
            evidence = validate_artifacts(dataset, report)
            self.assertEqual(evidence.requests, 2)
            self.assertEqual(
                evidence.dataset_sha256, hashlib.sha256(dataset_bytes).hexdigest()
            )
            self.assertEqual(
                evidence.report_sha256, hashlib.sha256(report_bytes).hexdigest()
            )
            self.assertEqual(dataset.read_bytes(), dataset_bytes)
            self.assertEqual(report.read_bytes(), report_bytes)

    def test_mismatch_and_invalid_rows_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "synthetic_test.jsonl"
            report = root / "synthetic_test.json"
            report.write_text('{"requests": 2}', encoding="utf-8")
            dataset.write_text('{"request": 1}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Expected 2 dataset rows"):
                validate_artifacts(dataset, report)
            for content in ('{"request": NaN}\n', "[]\n", "{\n", "\n"):
                with self.subTest(content=content):
                    dataset.write_text(content, encoding="utf-8")
                    with self.assertRaises((ValueError, TypeError)):
                        validate_artifacts(dataset, report)

    def test_invalid_or_missing_count_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "synthetic_test.jsonl"
            report = root / "synthetic_test.json"
            dataset.write_text("", encoding="utf-8")
            for count in (True, -1, 1.5, None):
                with self.subTest(count=count):
                    report.write_text(json.dumps({"requests": count}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "non-negative integer"):
                        validate_artifacts(dataset, report)
