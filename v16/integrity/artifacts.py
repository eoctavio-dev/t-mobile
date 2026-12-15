"""Validate campaign artifacts without modifying them."""

import gzip
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArtifactEvidence:
    requests: int
    dataset_sha256: str
    report_sha256: str


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_artifacts(dataset: Path, report: Path) -> ArtifactEvidence:
    """Validate a JSONL campaign and its summary, returning hashes of both files.

    The dataset hash covers its stored bytes, including compression if present.
    A missing or malformed artifact is an error, not evidence of completion.
    """
    report_bytes = report.read_bytes()
    summary = json.loads(report_bytes, parse_constant=_reject_constant)
    if not isinstance(summary, dict):
        raise TypeError("Report must be a JSON object")
    expected = summary.get("requests")
    if isinstance(expected, bool) or not isinstance(expected, int) or expected < 0:
        raise ValueError("Report requests must be a non-negative integer")

    before = _digest(dataset)
    opener = gzip.open if dataset.suffix == ".gz" else open
    count = 0
    with opener(dataset, "rt", encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            try:
                row = json.loads(line, parse_constant=_reject_constant)
            except (json.JSONDecodeError, ValueError) as error:
                raise ValueError(f"{dataset}:{line_number}: invalid JSON") from error
            if not isinstance(row, dict):
                raise TypeError(f"{dataset}:{line_number}: expected JSON object")
            count += 1
    after = _digest(dataset)
    if before != after:
        raise ValueError("Dataset changed during validation")
    if count != expected:
        raise ValueError(f"Expected {expected} dataset rows, found {count}")
    if report.read_bytes() != report_bytes:
        raise ValueError("Report changed during validation")
    return ArtifactEvidence(
        requests=count,
        dataset_sha256=after,
        report_sha256=hashlib.sha256(report_bytes).hexdigest(),
    )
