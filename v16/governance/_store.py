"""Append-only versioned records for governance modules."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_DATABASE = Path("v16/state/governance.sqlite3")


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class GovernanceStore:
    """SQLite version history with optimistic concurrency and hash chaining."""

    def __init__(self, database: Path = DEFAULT_DATABASE) -> None:
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS governance_revisions (
                    kind TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    recorded_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_sha256 TEXT,
                    revision_sha256 TEXT NOT NULL,
                    PRIMARY KEY (kind, item_id, revision)
                )
                """
            )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA synchronous=FULL")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def append(
        self,
        kind: str,
        item_id: str,
        payload: Mapping[str, Any],
        *,
        expected_revision: int,
    ) -> dict[str, Any]:
        if kind not in {"adr", "registry"}:
            raise ValueError("Unknown governance record kind")
        if not isinstance(item_id, str) or not item_id.strip():
            raise ValueError("Governance record ID must be non-empty")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected_revision must be a non-negative integer")
        payload_json = canonical(payload)
        normalized = json.loads(payload_json)
        if not isinstance(normalized, dict):
            raise TypeError("Governance payload must be a JSON object")
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT * FROM governance_revisions
                WHERE kind=? AND item_id=? ORDER BY revision
                """,
                (kind, item_id),
            ).fetchall()
            verified = self._verify(rows)
            current = verified[-1] if verified else None
            actual_revision = current["revision"] if current else 0
            if expected_revision != actual_revision:
                raise ValueError(
                    f"Stale revision: expected {expected_revision}, actual {actual_revision}"
                )
            body = {
                "kind": kind,
                "item_id": item_id,
                "revision": actual_revision + 1,
                "recorded_at": datetime.now(UTC).isoformat(),
                "previous_sha256": current["revision_sha256"] if current else None,
                "payload": normalized,
            }
            revision_sha256 = hashlib.sha256(
                canonical(body).encode("utf-8")
            ).hexdigest()
            connection.execute(
                """
                INSERT INTO governance_revisions
                (kind, item_id, revision, recorded_at, payload_json,
                 previous_sha256, revision_sha256)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    kind,
                    item_id,
                    body["revision"],
                    body["recorded_at"],
                    payload_json,
                    body["previous_sha256"],
                    revision_sha256,
                ),
            )
        return {**body, "revision_sha256": revision_sha256}

    @staticmethod
    def _verify(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        previous = None
        result = []
        for expected, row in enumerate(rows, 1):
            body = {
                "kind": row["kind"],
                "item_id": row["item_id"],
                "revision": row["revision"],
                "recorded_at": row["recorded_at"],
                "previous_sha256": row["previous_sha256"],
                "payload": json.loads(row["payload_json"]),
            }
            digest = hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
            if (
                body["revision"] != expected
                or body["previous_sha256"] != previous
                or digest != row["revision_sha256"]
            ):
                raise ValueError("Governance history failed integrity verification")
            previous = digest
            result.append({**body, "revision_sha256": digest})
        return result

    def history(self, kind: str, item_id: str) -> list[dict[str, Any]]:
        if kind not in {"adr", "registry"}:
            raise ValueError("Unknown governance record kind")
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM governance_revisions
                WHERE kind=? AND item_id=? ORDER BY revision
                """,
                (kind, item_id),
            ).fetchall()
        if not rows:
            raise KeyError(item_id)
        return self._verify(rows)

    def get(
        self, kind: str, item_id: str, *, revision: int | None = None
    ) -> dict[str, Any]:
        history = self.history(kind, item_id)
        if revision is None:
            return history[-1]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("revision must be a positive integer")
        if revision > len(history):
            raise KeyError((item_id, revision))
        return history[revision - 1]

    def ids(self, kind: str) -> list[str]:
        if kind not in {"adr", "registry"}:
            raise ValueError("Unknown governance record kind")
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT item_id FROM governance_revisions WHERE kind=? ORDER BY item_id",
                (kind,),
            ).fetchall()
        return [row["item_id"] for row in rows]
