"""Versioned requirements, SLOs, IAM constraints and risk records."""

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from v16.governance._render import json_document, json_fence
from v16.governance._store import DEFAULT_DATABASE, GovernanceStore
from v16.governance.adr_manager import (
    SHA256,
    TraceabilityLink,
    verify_experiment_link,
    verify_local_artifact,
)

CATEGORIES = {
    "TECHNICAL_REQUIREMENT",
    "SLO",
    "IAM_CONSTRAINT",
    "ASSUMPTION",
    "RISK",
    "ACCEPTANCE_CRITERION",
    "DISCOVERY_QUESTION",
}
STATUSES = {"CONFIRMED", "PROPOSED", "PENDING_VALIDATION"}


@dataclass(frozen=True)
class EvidenceReference:
    ref: str
    sha256: str | None


@dataclass(frozen=True)
class RegistryReference:
    entry_id: str
    revision: int


@dataclass(frozen=True)
class FMEA:
    severity: int
    occurrence: int
    detection: int
    scale_min: int
    scale_max: int


@dataclass(frozen=True)
class RegistryEntry:
    entry_id: str
    category: str
    title: str
    description: str
    status: str
    details: Mapping[str, Any]
    evidence: Sequence[EvidenceReference]
    references: Sequence[RegistryReference]
    fmea: FMEA | None = None


@dataclass(frozen=True)
class ChainArtifacts:
    ledger_database: Path
    dataset: Path
    analysis_artifact: Path
    evidence_artifact: Path
    peer_review_artifact: Path


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _revision(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _json_value(value: object) -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float) and math.isfinite(value):
        return
    if isinstance(value, list):
        for item in value:
            _json_value(item)
        return
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        for item in value.values():
            _json_value(item)
        return
    raise ValueError("details must contain finite JSON values with string keys")


def _fmea(value: FMEA) -> dict[str, int]:
    if not isinstance(value, FMEA):
        raise TypeError("Risk FMEA must be an FMEA value")
    low, high = (
        _revision(value.scale_min, "scale_min"),
        _revision(value.scale_max, "scale_max"),
    )
    if low >= high:
        raise ValueError("FMEA scale_min must be less than scale_max")
    ratings = {
        "severity": _revision(value.severity, "severity"),
        "occurrence": _revision(value.occurrence, "occurrence"),
        "detection": _revision(value.detection, "detection"),
    }
    if any(not low <= rating <= high for rating in ratings.values()):
        raise ValueError("FMEA ratings must lie within the declared scale")
    return {
        **ratings,
        "scale_min": low,
        "scale_max": high,
        "rpn": math.prod(ratings.values()),
    }


def _slo_details(details: Mapping[str, Any]) -> list[str]:
    required = ("metric", "operator", "threshold", "unit", "window")
    missing = [
        field for field in required if field not in details or details[field] is None
    ]
    for field in ("metric", "unit", "window"):
        if field in details and details[field] is not None:
            _text(details[field], f"SLO {field}")
    if (
        "operator" in details
        and details["operator"] is not None
        and details["operator"] not in {"LT", "LTE", "GT", "GTE"}
    ):
        raise ValueError("SLO operator must be LT, LTE, GT or GTE")
    if "threshold" in details and details["threshold"] is not None:
        value = details["threshold"]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("SLO threshold must be a finite number")
    return missing


class Registry:
    """Persist immutable registry revisions in the shared governance database."""

    def __init__(self, database: Path = DEFAULT_DATABASE) -> None:
        self.store = GovernanceStore(database)

    def save(self, entry: RegistryEntry, *, expected_revision: int) -> dict[str, Any]:
        if not isinstance(entry, RegistryEntry):
            raise TypeError("entry must be a RegistryEntry")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected_revision must be a non-negative integer")
        _text(entry.entry_id, "entry_id")
        _text(entry.title, "title")
        _text(entry.description, "description")
        if entry.category not in CATEGORIES or entry.status not in STATUSES:
            raise ValueError("Unknown registry category or status")
        if not isinstance(entry.details, Mapping):
            raise TypeError("details must be a mapping")
        details = dict(entry.details)
        _json_value(details)
        if not isinstance(entry.evidence, Sequence) or isinstance(
            entry.evidence, (str, bytes)
        ):
            raise TypeError("evidence must be a sequence")
        evidence = []
        seen_evidence: set[str] = set()
        for item in entry.evidence:
            if not isinstance(item, EvidenceReference):
                raise TypeError("evidence items must be EvidenceReference values")
            ref = _text(item.ref, "evidence.ref")
            if ref in seen_evidence:
                raise ValueError("Duplicate evidence reference")
            seen_evidence.add(ref)
            if item.sha256 is not None and (
                not isinstance(item.sha256, str) or not SHA256.fullmatch(item.sha256)
            ):
                raise ValueError("Evidence SHA-256 must be lowercase hexadecimal")
            evidence.append(asdict(item))
        if entry.status == "CONFIRMED" and (
            not evidence or any(item["sha256"] is None for item in evidence)
        ):
            raise ValueError("Confirmed entries require hashed evidence references")
        if not isinstance(entry.references, Sequence) or isinstance(
            entry.references, (str, bytes)
        ):
            raise TypeError("references must be a sequence")
        references = []
        seen_references = set()
        for reference in entry.references:
            if not isinstance(reference, RegistryReference):
                raise TypeError("references must be RegistryReference values")
            _text(reference.entry_id, "reference.entry_id")
            _revision(reference.revision, "reference.revision")
            if reference.entry_id == entry.entry_id:
                raise ValueError("An entry cannot reference itself")
            key = (reference.entry_id, reference.revision)
            if key in seen_references:
                raise ValueError("Duplicate registry reference")
            seen_references.add(key)
            self.store.get("registry", reference.entry_id, revision=reference.revision)
            references.append(asdict(reference))
        if entry.category != "RISK" and entry.fmea is not None:
            raise ValueError("FMEA is only valid for a risk")
        fmea = _fmea(entry.fmea) if entry.fmea is not None else None
        missing = _slo_details(details) if entry.category == "SLO" else []
        if entry.category == "RISK" and fmea is None:
            missing.append("fmea")
        if entry.status == "CONFIRMED" and missing:
            raise ValueError(f"Confirmed entry is incomplete: {', '.join(missing)}")
        if expected_revision:
            previous = self.get(entry.entry_id)
            if previous["payload"]["entry"]["category"] != entry.category:
                raise ValueError("Registry category cannot change between revisions")
        payload = {
            "entry": {
                "entry_id": entry.entry_id,
                "category": entry.category,
                "title": entry.title,
                "description": entry.description,
                "status": entry.status,
                "details": details,
                "evidence": evidence,
                "references": references,
                "fmea": fmea,
            },
            "missing_fields": missing,
            "assurance": "EVIDENCE_DECLARED_NOT_INDEPENDENTLY_VERIFIED",
        }
        return self.store.append(
            "registry", entry.entry_id, payload, expected_revision=expected_revision
        )

    def get(self, entry_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return self.store.get("registry", entry_id, revision=revision)

    def history(self, entry_id: str) -> list[dict[str, Any]]:
        return self.store.history("registry", entry_id)

    def ids(self) -> list[str]:
        return self.store.ids("registry")


def render_json(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "registry":
        raise ValueError("Expected a registry revision")
    return json_document(record)


def render_markdown(record: Mapping[str, Any]) -> str:
    if record.get("kind") != "registry":
        raise ValueError("Expected a registry revision")
    revision = _revision(record.get("revision"), "revision")
    sections = ["# Governance registry entry", f"Revision: {revision}"]
    entry = record["payload"]["entry"]
    for key in (
        "entry_id",
        "category",
        "title",
        "description",
        "status",
        "details",
        "evidence",
        "references",
        "fmea",
    ):
        sections.extend((f"## {key}", json_fence(entry[key])))
    sections.extend(
        (
            "## missing_fields",
            json_fence(record["payload"]["missing_fields"]),
            "Evidence references are declared and are not independently verified.",
        )
    )
    return "\n\n".join(sections) + "\n"


def verify_registry_evidence(
    registry: Registry,
    entry_id: str,
    *,
    revision: int,
    ref: str,
    path: Path,
) -> dict[str, Any]:
    """Verify one registered evidence artifact's bytes, not its authenticity."""
    revision = _revision(revision, "revision")
    record = registry.get(entry_id, revision=revision)
    references = record["payload"]["entry"]["evidence"]
    matches = [item for item in references if item["ref"] == ref]
    if len(matches) != 1:
        raise ValueError("Evidence reference is absent or ambiguous")
    digest = matches[0]["sha256"]
    if digest is None:
        raise ValueError("Evidence reference has no recorded SHA-256")
    return {
        "entry_id": entry_id,
        "revision": revision,
        "entry_revision_sha256": record["revision_sha256"],
        "ref": ref,
        "artifact": verify_local_artifact(path, digest),
        "limitation": "Content matching does not authenticate its source or claims.",
    }


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _verified_document(path: Path, expected: str | None) -> tuple[dict[str, Any], str]:
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise ValueError("Each linked document requires a recorded SHA-256")
    content = path.read_bytes()
    actual = hashlib.sha256(content).hexdigest()
    if actual != expected:
        raise ValueError(f"Document SHA-256 does not match: {path}")
    document = json.loads(
        content, parse_constant=_reject_constant, object_pairs_hook=_unique_pairs
    )
    if not isinstance(document, dict):
        raise TypeError("Linked document must be a JSON object")
    return document, actual


def verify_traceability_chain(
    registry: Registry,
    decision_id: str,
    *,
    adr_revision: int,
    trace_index: int,
    ledger_database: Path,
    dataset: Path,
    analysis_artifact: Path,
    evidence_artifact: Path,
    peer_review_artifact: Path,
) -> dict[str, Any]:
    """Verify one pinned chain's local content and IDs, not its authenticity."""
    if (
        isinstance(trace_index, bool)
        or not isinstance(trace_index, int)
        or trace_index < 0
    ):
        raise ValueError("trace_index must be a non-negative integer")
    adr_revision = _revision(adr_revision, "adr_revision")
    record = registry.store.get("adr", decision_id, revision=adr_revision)
    payload = record["payload"]
    links = payload["traceability"]
    if trace_index >= len(links):
        raise IndexError("Traceability link does not exist")
    link = TraceabilityLink(**links[trace_index])
    adr = payload["adr"]
    if (
        link.decision_id != decision_id
        or adr["decision_id"] != decision_id
        or link.requirement_id not in adr["requirements"]
        or link.architecture_id not in adr["architectural_alternatives"]
        or link.evidence_ref not in adr["experimental_evidence"]
        or link.peer_review_ref is None
    ):
        raise ValueError("A complete chain requires the decision and peer review")
    if link.requirement_revision is None:
        raise ValueError("A complete chain requires a pinned requirement revision")
    requirement = registry.get(link.requirement_id, revision=link.requirement_revision)
    item = requirement["payload"]["entry"]
    if (
        item["category"] != "TECHNICAL_REQUIREMENT"
        or item["entry_id"] != link.requirement_id
    ):
        raise ValueError(
            "Traceability requirement must refer to a technical requirement"
        )
    experiment = verify_experiment_link(
        link, ledger_database=ledger_database, dataset=dataset
    )
    analysis, analysis_hash = _verified_document(
        analysis_artifact, link.statistical_analysis_sha256
    )
    evidence, evidence_hash = _verified_document(
        evidence_artifact, link.evidence_sha256
    )
    review, review_hash = _verified_document(
        peer_review_artifact, link.peer_review_sha256
    )
    if (
        analysis.get("analysis_ref") != link.statistical_analysis_ref
        or analysis.get("experiment_id") != link.experiment_id
        or analysis.get("dataset_sha256") != link.dataset_sha256
    ):
        raise ValueError("Statistical analysis does not match experiment and dataset")
    if (
        evidence.get("evidence_ref") != link.evidence_ref
        or evidence.get("statistical_analysis_ref") != link.statistical_analysis_ref
        or evidence.get("statistical_analysis_sha256") != analysis_hash
        or evidence.get("decision_id") != decision_id
    ):
        raise ValueError("Evidence does not match the analysis and decision")
    if (
        review.get("peer_review_ref") != link.peer_review_ref
        or review.get("decision_id") != decision_id
        or review.get("evidence_ref") != link.evidence_ref
        or review.get("review_status") != "REVIEWED"
    ):
        raise ValueError("Peer review does not match the decision and evidence")
    _text(review.get("reviewer"), "peer review reviewer")
    return {
        "scope": "ONE_TRACEABILITY_LINK",
        "decision_id": decision_id,
        "adr_revision": adr_revision,
        "adr_revision_sha256": record["revision_sha256"],
        "unlinked_requirements": payload[
            "unlinked_requirements_for_selected_architecture"
        ],
        "other_links_not_verified": len(links) - 1,
        "requirement_id": link.requirement_id,
        "requirement_revision": link.requirement_revision,
        "requirement_revision_sha256": requirement["revision_sha256"],
        "requirement_status": item["status"],
        "adr_approval_status": adr["approval_status"],
        "adr_review_status": adr["review_status"],
        "architecture_id": link.architecture_id,
        "experiment": experiment,
        "analysis": {"ref": link.statistical_analysis_ref, "sha256": analysis_hash},
        "evidence": {"ref": link.evidence_ref, "sha256": evidence_hash},
        "peer_review": {"ref": link.peer_review_ref, "sha256": review_hash},
        "assurance": "STRUCTURAL_LINKS_AND_CONTENT_HASHES_MATCHED_NOT_AUTHENTICATED",
        "not_verified": [
            "requirement_backing_evidence",
            "source_authenticity",
            "reviewer_authority",
            "scientific_correctness",
        ],
        "limitation": "Sources, scientific correctness and reviewer authority require independent verification.",
    }


def verify_adr_traceability(
    registry: Registry,
    decision_id: str,
    *,
    adr_revision: int,
    artifacts: Sequence[ChainArtifacts],
) -> dict[str, Any]:
    """Verify every declared chain after all selected requirements are linked."""
    record = registry.store.get("adr", decision_id, revision=adr_revision)
    payload = record["payload"]
    if payload["unlinked_requirements_for_selected_architecture"]:
        raise ValueError("ADR has requirements without a selected-architecture link")
    links = payload["traceability"]
    if not isinstance(artifacts, Sequence) or isinstance(artifacts, (str, bytes)):
        raise TypeError("artifacts must be a sequence")
    if not links or len(artifacts) != len(links):
        raise ValueError("Every declared traceability link needs its artifacts")
    verified = []
    for index, item in enumerate(artifacts):
        if not isinstance(item, ChainArtifacts):
            raise TypeError("Each artifact set must be a ChainArtifacts value")
        verified.append(
            verify_traceability_chain(
                registry,
                decision_id,
                adr_revision=adr_revision,
                trace_index=index,
                ledger_database=item.ledger_database,
                dataset=item.dataset,
                analysis_artifact=item.analysis_artifact,
                evidence_artifact=item.evidence_artifact,
                peer_review_artifact=item.peer_review_artifact,
            )
        )
    return {
        "decision_id": decision_id,
        "adr_revision": adr_revision,
        "verified_links": verified,
        "assurance": "ALL_DECLARED_LINKS_CONTENT_MATCHED_NOT_AUTHENTICATED",
        "limitation": "Source authenticity, requirement backing evidence, reviewer authority and scientific correctness require independent verification.",
    }
