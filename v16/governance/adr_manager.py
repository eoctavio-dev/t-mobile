"""Versioned ADRs with explicitly declared evidence relationships."""

import hashlib
import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from v16.governance._render import json_document, json_fence
from v16.governance._store import DEFAULT_DATABASE, GovernanceStore

ADR_FIELDS = (
    "decision_id",
    "problem_statement",
    "requirements",
    "constraints",
    "assumptions",
    "architectural_alternatives",
    "evaluation_criteria",
    "mathematical_models",
    "experimental_evidence",
    "statistical_confidence",
    "risks",
    "trade_offs",
    "selected_architecture",
    "rejected_alternatives",
    "limitations",
    "review_status",
    "approval_status",
    "rollback_strategy",
    "revalidation_criteria",
)
LIST_FIELDS = {
    "requirements",
    "constraints",
    "assumptions",
    "architectural_alternatives",
    "evaluation_criteria",
    "mathematical_models",
    "experimental_evidence",
    "risks",
    "trade_offs",
    "rejected_alternatives",
    "limitations",
    "revalidation_criteria",
}
REVIEW_STATUSES = {"PENDING", "IN_REVIEW", "CHANGES_REQUESTED", "REVIEWED", "REJECTED"}
APPROVAL_STATUSES = {"PENDING", "APPROVED", "REJECTED"}
SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class TraceabilityLink:
    requirement_id: str
    architecture_id: str
    experiment_id: str
    dataset_sha256: str
    statistical_analysis_ref: str
    evidence_ref: str
    decision_id: str
    peer_review_ref: str | None
    requirement_revision: int | None = None
    statistical_analysis_sha256: str | None = None
    evidence_sha256: str | None = None
    peer_review_sha256: str | None = None

"""Versioned ADRs with explicitly declared evidence relationships."""

import hashlib
import re
import sqlite3
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from v16.governance._render import json_document, json_fence
from v16.governance._store import DEFAULT_DATABASE, GovernanceStore

ADR_FIELDS = (
    "decision_id",
    "problem_statement",
    "requirements",
    "constraints",
    "assumptions",
    "architectural_alternatives",
    "evaluation_criteria",
    "mathematical_models",
    "experimental_evidence",
    "statistical_confidence",
    "risks",
    "trade_offs",
    "selected_architecture",
    "rejected_alternatives",
    "limitations",
    "review_status",
    "approval_status",
    "rollback_strategy",
    "revalidation_criteria",
)
LIST_FIELDS = {
    "requirements",
    "constraints",
    "assumptions",
    "architectural_alternatives",
    "evaluation_criteria",
    "mathematical_models",
    "experimental_evidence",
    "risks",
    "trade_offs",
    "rejected_alternatives",
    "limitations",
    "revalidation_criteria",
}
REVIEW_STATUSES = {"PENDING", "IN_REVIEW", "CHANGES_REQUESTED", "REVIEWED", "REJECTED"}
APPROVAL_STATUSES = {"PENDING", "APPROVED", "REJECTED"}
SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class TraceabilityLink:
    requirement_id: str
    architecture_id: str
    experiment_id: str
    dataset_sha256: str
    statistical_analysis_ref: str
    evidence_ref: str
    decision_id: str
    peer_review_ref: str | None
    requirement_revision: int | None = None
    statistical_analysis_sha256: str | None = None
    evidence_sha256: str | None = None
    peer_review_sha256: str | None = None


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _validate(
    adr: Mapping[str, Any], links: Sequence[TraceabilityLink]
) -> dict[str, Any]:
    if not isinstance(adr, Mapping) or set(adr) != set(ADR_FIELDS):
        raise ValueError("ADR must contain exactly the 19 required fields")
    if not isinstance(links, Sequence) or isinstance(links, (str, bytes)):
        raise TypeError("Traceability links must be a sequence")
    normalized: dict[str, Any] = {}
    for field in ADR_FIELDS:
        value = adr[field]
        if field in LIST_FIELDS:
            if not isinstance(value, list):
                raise TypeError(f"{field} must be a list of strings")
            normalized[field] = [_text(item, field) for item in value]
        else:
            normalized[field] = _text(value, field)
    if normalized["review_status"] not in REVIEW_STATUSES:
        raise ValueError("Unknown ADR review_status")
    if normalized["approval_status"] not in APPROVAL_STATUSES:
        raise ValueError("Unknown ADR approval_status")
    requirements = normalized["requirements"]
    alternatives = normalized["architectural_alternatives"]
    rejected = normalized["rejected_alternatives"]
    for field in (
        "requirements",
        "architectural_alternatives",
        "rejected_alternatives",
    ):
        if len(set(normalized[field])) != len(normalized[field]):
            raise ValueError(f"Duplicate values in {field}")
    if not requirements or len(alternatives) < 2:
        raise ValueError("ADR requires requirements and at least two alternatives")
    selected = normalized["selected_architecture"]
    if selected not in alternatives or not set(rejected) <= set(alternatives) - {
        selected
    }:
        raise ValueError("Selected/rejected architectures must match the alternatives")
    declared = []
    seen = set()
    for link in links:
        if not isinstance(link, TraceabilityLink):
            raise TypeError("Traceability entries must be TraceabilityLink values")
        for field in (
            "requirement_id",
            "architecture_id",
            "experiment_id",
            "statistical_analysis_ref",
            "evidence_ref",
            "decision_id",
        ):
            _text(getattr(link, field), field)
        if not isinstance(link.dataset_sha256, str) or not SHA256.fullmatch(
            link.dataset_sha256
        ):
            raise ValueError("dataset_sha256 must be a lowercase SHA-256 digest")
        if link.peer_review_ref is not None:
            _text(link.peer_review_ref, "peer_review_ref")
        if link.requirement_revision is not None and (
            isinstance(link.requirement_revision, bool)
            or not isinstance(link.requirement_revision, int)
            or link.requirement_revision < 1
        ):
            raise ValueError("requirement_revision must be a positive integer")
        for field in (
            "statistical_analysis_sha256",
            "evidence_sha256",
            "peer_review_sha256",
        ):
            digest = getattr(link, field)
            if digest is not None and (
                not isinstance(digest, str) or not SHA256.fullmatch(digest)
            ):
                raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        if link.peer_review_sha256 is not None and link.peer_review_ref is None:
            raise ValueError("peer_review_sha256 requires a peer_review_ref")
        if (
            link.requirement_id not in requirements
            or link.architecture_id not in alternatives
            or link.decision_id != normalized["decision_id"]
            or link.evidence_ref not in normalized["experimental_evidence"]
        ):
            raise ValueError("Traceability link does not match the ADR")
        identity = (
            link.requirement_id,
            link.architecture_id,
            link.experiment_id,
            link.dataset_sha256,
            link.statistical_analysis_ref,
            link.evidence_ref,
            link.peer_review_ref,
            link.requirement_revision,
            link.statistical_analysis_sha256,
            link.evidence_sha256,
            link.peer_review_sha256,
        )
        if identity in seen:
            raise ValueError("Duplicate traceability link")
        seen.add(identity)
        declared.append(asdict(link))
    missing = [
        requirement
        for requirement in requirements
        if not any(
            link.requirement_id == requirement and link.architecture_id == selected
            for link in links
        )
    ]
    if normalized["approval_status"] == "APPROVED":
        if normalized["review_status"] != "REVIEWED":
            raise ValueError("Approved ADR requires review_status REVIEWED")
        if missing:
            raise ValueError(
                "Approved ADR requires reviewed evidence for every requirement; "
                f"unlinked: {missing}"
            )
        if set(rejected) != set(alternatives) - {selected}:
            raise ValueError("Approved ADR must account for every rejected alternative")
        if any(
            not link.peer_review_ref
            for link in links
            if link.architecture_id == selected
        ):
            raise ValueError(
                "Approved ADR requires a peer review reference for each selected link"
            )
    return {
        "adr": normalized,
        "traceability": declared,
        "unlinked_requirements_for_selected_architecture": missing,
        "assurance": "REFERENCES_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
    }


def verify_local_artifact(path: Path, expected_sha256: str) -> dict[str, str]:
    """Verify stored bytes, without claiming their source or meaning is authentic."""
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")

    def digest() -> str:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()

    first, second = digest(), digest()
    if first != second:
        raise ValueError("Artifact changed during verification")
    if first != expected_sha256:
        raise ValueError("Artifact SHA-256 does not match")
    return {"path": str(path), "sha256": first, "verification": "CONTENT_MATCHED"}


def verify_experiment_link(
    link: TraceabilityLink, *, ledger_database: Path, dataset: Path
) -> dict[str, object]:
    """Verify dataset bytes and the completed experiment's ledger relationship."""
    if not isinstance(link, TraceabilityLink):
        raise TypeError("link must be a TraceabilityLink")
    if not ledger_database.is_file():
        raise FileNotFoundError(ledger_database)
    with closing(
        sqlite3.connect(f"{ledger_database.resolve().as_uri()}?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            """SELECT experiment_id, architecture_id, status, dataset_sha256
               FROM experiments WHERE experiment_id=?""",
            (_text(link.experiment_id, "experiment_id"),),
        ).fetchone()
    if row is None:
        raise ValueError("Experiment is absent from the ledger")
    if (
        row["status"] != "COMPLETED"
        or row["architecture_id"] != link.architecture_id
        or row["dataset_sha256"] != link.dataset_sha256
    ):
        raise ValueError("Ledger experiment, architecture or dataset does not match")
    artifact = verify_local_artifact(dataset, link.dataset_sha256)
    return {
        "experiment_id": link.experiment_id,
        "architecture_id": link.architecture_id,
        "dataset": artifact,
        "verification": "DATASET_AND_LEDGER_MATCHED",
        "not_verified": [
            "requirement",
            "statistical_analysis",
            "evidence",
            "peer_review",
        ],
    }


def render_json(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "adr":
        raise ValueError("Expected an ADR revision")
    return json_document(record)


def render_markdown(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "adr":
        raise ValueError("Expected an ADR revision")
    if (
        isinstance(record.get("revision"), bool)
        or not isinstance(record.get("revision"), int)
        or record["revision"] < 1
    ):
        raise ValueError("ADR revision must be a positive integer")
    payload = record["payload"]
    sections = ["# Architecture Decision Record", f"Revision: {record['revision']}"]
    for field in ADR_FIELDS:
        sections.extend((f"## {field}", json_fence(payload["adr"][field])))
    sections.extend(
        (
            "## traceability",
            json_fence(payload["traceability"]),
            "References are declared and are not independently verified.",
        )
    )
    return "\n\n".join(sections) + "\n"


class ADRManager:
    """Store immutable ADR revisions in the shared governance database."""

    def __init__(self, database: Path = DEFAULT_DATABASE) -> None:
        self.store = GovernanceStore(database)

    def save(
        self,
        adr: Mapping[str, Any],
        links: Sequence[TraceabilityLink],
        *,
        expected_revision: int,
    ) -> dict[str, Any]:
        payload = _validate(adr, links)
        return self.store.append(
            "adr",
            payload["adr"]["decision_id"],
            payload,
            expected_revision=expected_revision,
        )

    def get(self, decision_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return self.store.get("adr", decision_id, revision=revision)

    def history(self, decision_id: str) -> list[dict[str, Any]]:
        return self.store.history("adr", decision_id)

def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _validate(
    adr: Mapping[str, Any], links: Sequence[TraceabilityLink]
) -> dict[str, Any]:
    if not isinstance(adr, Mapping) or set(adr) != set(ADR_FIELDS):
        raise ValueError("ADR must contain exactly the 19 required fields")
    if not isinstance(links, Sequence) or isinstance(links, (str, bytes)):
        raise TypeError("Traceability links must be a sequence")
    normalized: dict[str, Any] = {}
    for field in ADR_FIELDS:
        value = adr[field]
        if field in LIST_FIELDS:
            if not isinstance(value, list):
                raise TypeError(f"{field} must be a list of strings")
            normalized[field] = [_text(item, field) for item in value]
        else:
            normalized[field] = _text(value, field)
    if normalized["review_status"] not in REVIEW_STATUSES:
        raise ValueError("Unknown ADR review_status")
    if normalized["approval_status"] not in APPROVAL_STATUSES:
        raise ValueError("Unknown ADR approval_status")
    requirements = normalized["requirements"]
    alternatives = normalized["architectural_alternatives"]
    rejected = normalized["rejected_alternatives"]
    for field in (
        "requirements",
        "architectural_alternatives",
        "rejected_alternatives",
    ):
        if len(set(normalized[field])) != len(normalized[field]):
            raise ValueError(f"Duplicate values in {field}")
    if not requirements or len(alternatives) < 2:
        raise ValueError("ADR requires requirements and at least two alternatives")
    selected = normalized["selected_architecture"]
    if selected not in alternatives or not set(rejected) <= set(alternatives) - {
        selected
    }:
        raise ValueError("Selected/rejected architectures must match the alternatives")
    declared = []
    seen = set()
    for link in links:
        if not isinstance(link, TraceabilityLink):
            raise TypeError("Traceability entries must be TraceabilityLink values")
        for field in (
            "requirement_id",
            "architecture_id",
            "experiment_id",
            "statistical_analysis_ref",
            "evidence_ref",
            "decision_id",
        ):
            _text(getattr(link, field), field)
        if not isinstance(link.dataset_sha256, str) or not SHA256.fullmatch(
            link.dataset_sha256
        ):
            raise ValueError("dataset_sha256 must be a lowercase SHA-256 digest")
        if link.peer_review_ref is not None:
            _text(link.peer_review_ref, "peer_review_ref")
        if link.requirement_revision is not None and (
            isinstance(link.requirement_revision, bool)
            or not isinstance(link.requirement_revision, int)
            or link.requirement_revision < 1
        ):
            raise ValueError("requirement_revision must be a positive integer")
        for field in (
            "statistical_analysis_sha256",
            "evidence_sha256",
            "peer_review_sha256",
        ):
            digest = getattr(link, field)
            if digest is not None and (
                not isinstance(digest, str) or not SHA256.fullmatch(digest)
            ):
                raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        if link.peer_review_sha256 is not None and link.peer_review_ref is None:
            raise ValueError("peer_review_sha256 requires a peer_review_ref")
        if (
            link.requirement_id not in requirements
            or link.architecture_id not in alternatives
            or link.decision_id != normalized["decision_id"]
            or link.evidence_ref not in normalized["experimental_evidence"]
        ):
            raise ValueError("Traceability link does not match the ADR")
        identity = (
            link.requirement_id,
            link.architecture_id,
            link.experiment_id,
            link.dataset_sha256,
            link.statistical_analysis_ref,
            link.evidence_ref,
            link.peer_review_ref,
            link.requirement_revision,
            link.statistical_analysis_sha256,
            link.evidence_sha256,
            link.peer_review_sha256,
        )
        if identity in seen:
            raise ValueError("Duplicate traceability link")
        seen.add(identity)
        declared.append(asdict(link))
    missing = [
        requirement
        for requirement in requirements
        if not any(
            link.requirement_id == requirement and link.architecture_id == selected
            for link in links
        )
    ]
    if normalized["approval_status"] == "APPROVED":
        if normalized["review_status"] != "REVIEWED":
            raise ValueError("Approved ADR requires review_status REVIEWED")
        if missing:
            raise ValueError(
                "Approved ADR requires reviewed evidence for every requirement; "
                f"unlinked: {missing}"
            )
        if set(rejected) != set(alternatives) - {selected}:
            raise ValueError("Approved ADR must account for every rejected alternative")
        if any(
            not link.peer_review_ref
            for link in links
            if link.architecture_id == selected
        ):
            raise ValueError(
                "Approved ADR requires a peer review reference for each selected link"
            )
    return {
        "adr": normalized,
        "traceability": declared,
        "unlinked_requirements_for_selected_architecture": missing,
        "assurance": "REFERENCES_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
    }


def verify_local_artifact(path: Path, expected_sha256: str) -> dict[str, str]:
    """Verify stored bytes, without claiming their source or meaning is authentic."""
    if not isinstance(expected_sha256, str) or not SHA256.fullmatch(expected_sha256):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest")

    def digest() -> str:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()

    first, second = digest(), digest()
    if first != second:
        raise ValueError("Artifact changed during verification")
    if first != expected_sha256:
        raise ValueError("Artifact SHA-256 does not match")
    return {"path": str(path), "sha256": first, "verification": "CONTENT_MATCHED"}


def verify_experiment_link(
    link: TraceabilityLink, *, ledger_database: Path, dataset: Path
) -> dict[str, object]:
    """Verify dataset bytes and the completed experiment's ledger relationship."""
    if not isinstance(link, TraceabilityLink):
        raise TypeError("link must be a TraceabilityLink")
    if not ledger_database.is_file():
        raise FileNotFoundError(ledger_database)
    with closing(
        sqlite3.connect(f"{ledger_database.resolve().as_uri()}?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        row = db.execute(
            """SELECT experiment_id, architecture_id, status, dataset_sha256
               FROM experiments WHERE experiment_id=?""",
            (_text(link.experiment_id, "experiment_id"),),
        ).fetchone()
    if row is None:
        raise ValueError("Experiment is absent from the ledger")
    if (
        row["status"] != "COMPLETED"
        or row["architecture_id"] != link.architecture_id
        or row["dataset_sha256"] != link.dataset_sha256
    ):
        raise ValueError("Ledger experiment, architecture or dataset does not match")
    artifact = verify_local_artifact(dataset, link.dataset_sha256)
    return {
        "experiment_id": link.experiment_id,
        "architecture_id": link.architecture_id,
        "dataset": artifact,
        "verification": "DATASET_AND_LEDGER_MATCHED",
        "not_verified": [
            "requirement",
            "statistical_analysis",
            "evidence",
            "peer_review",
        ],
    }


def render_json(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "adr":
        raise ValueError("Expected an ADR revision")
    return json_document(record)


def render_markdown(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "adr":
        raise ValueError("Expected an ADR revision")
    if (
        isinstance(record.get("revision"), bool)
        or not isinstance(record.get("revision"), int)
        or record["revision"] < 1
    ):
        raise ValueError("ADR revision must be a positive integer")
    payload = record["payload"]
    sections = ["# Architecture Decision Record", f"Revision: {record['revision']}"]
    for field in ADR_FIELDS:
        sections.extend((f"## {field}", json_fence(payload["adr"][field])))
    sections.extend(
        (
            "## traceability",
            json_fence(payload["traceability"]),
            "References are declared and are not independently verified.",
        )
    )
    return "\n\n".join(sections) + "\n"


class ADRManager:
    """Store immutable ADR revisions in the shared governance database."""

    def __init__(self, database: Path = DEFAULT_DATABASE) -> None:
        self.store = GovernanceStore(database)

    def save(
        self,
        adr: Mapping[str, Any],
        links: Sequence[TraceabilityLink],
        *,
        expected_revision: int,
    ) -> dict[str, Any]:
        payload = _validate(adr, links)
        return self.store.append(
            "adr",
            payload["adr"]["decision_id"],
            payload,
            expected_revision=expected_revision,
        )

    def get(self, decision_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return self.store.get("adr", decision_id, revision=revision)

    def history(self, decision_id: str) -> list[dict[str, Any]]:
        return self.store.history("adr", decision_id)
