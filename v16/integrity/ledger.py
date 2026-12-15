"""SQLite experiment ledger with an append-only, recoverable audit mirror."""

import fcntl
import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from v16.integrity.artifacts import validate_artifacts

DEFAULT_STATE = Path("v16/state")


def _json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class ExperimentLedger:
    """Persist experiments; SQLite is authoritative and JSONL mirrors its events."""

    def __init__(
        self,
        database: Path = DEFAULT_STATE / "experiment_ledger.db",
        backup: Path = DEFAULT_STATE / "experiment_ledger.jsonl",
    ) -> None:
        self.database = database
        self.backup = backup
        database.parent.mkdir(parents=True, exist_ok=True)
        backup.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS experiments (
                    experiment_id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    architecture_id TEXT NOT NULL,
                    scenario_id TEXT NOT NULL,
                    seed_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    git_commit_sha TEXT,
                    full_config_json TEXT NOT NULL,
                    dependency_versions TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    dataset_sha256 TEXT,
                    report_sha256 TEXT,
                    checkpoint_state TEXT,
                    UNIQUE(campaign_id, architecture_id, scenario_id, seed_id, config_hash)
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_json TEXT NOT NULL
                );
                """
            )
        self.sync_backup()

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

    @staticmethod
    def _record(connection: sqlite3.Connection, experiment_id: str) -> None:
        row = connection.execute(
            "SELECT * FROM experiments WHERE experiment_id = ?", (experiment_id,)
        ).fetchone()
        if row is None:
            raise KeyError(experiment_id)
        connection.execute(
            "INSERT INTO audit_events(snapshot_json) VALUES (?)", (_json(dict(row)),)
        )

    def sync_backup(self) -> None:
        """Recover committed audit events not yet written to the JSONL mirror."""
        lock_path = self.backup.with_suffix(self.backup.suffix + ".lock")
        with lock_path.open("a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            existing: dict[int, dict[str, Any]] = {}
            if self.backup.exists():
                with self.backup.open(encoding="utf-8") as source:
                    for line in source:
                        event = json.loads(line)
                        event_id = event["event_id"]
                        if (
                            isinstance(event_id, bool)
                            or not isinstance(event_id, int)
                            or event_id in existing
                        ):
                            raise ValueError("Invalid or duplicate backup event ID")
                        existing[event_id] = event["experiment"]
            with self.connect() as connection:
                events = connection.execute(
                    "SELECT event_id, snapshot_json FROM audit_events ORDER BY event_id"
                ).fetchall()
            expected = {
                event["event_id"]: json.loads(event["snapshot_json"])
                for event in events
            }
            if any(
                key not in expected or expected[key] != value
                for key, value in existing.items()
            ):
                raise ValueError("Backup diverges from SQLite audit events")
            with self.backup.open("a", encoding="utf-8") as output:
                for event in events:
                    if event["event_id"] not in existing:
                        output.write(
                            _json(
                                {
                                    "event_id": event["event_id"],
                                    "experiment": json.loads(event["snapshot_json"]),
                                }
                            )
                            + "\n"
                        )
                output.flush()
                os.fsync(output.fileno())

    def create(
        self,
        *,
        campaign_id: str,
        experiment_id: str,
        architecture_id: str,
        scenario_id: str,
        seed_id: str,
        config: dict[str, Any],
        dependency_versions: dict[str, str],
        git_commit_sha: str | None = None,
    ) -> str:
        ids = (campaign_id, experiment_id, architecture_id, scenario_id, seed_id)
        if any(not isinstance(value, str) or not value for value in ids):
            raise ValueError("Experiment identifiers must be non-empty strings")
        config_json = _json(config)
        config_hash = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
        with self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT experiment_id, git_commit_sha, dependency_versions FROM experiments
                WHERE campaign_id=? AND architecture_id=? AND scenario_id=?
                  AND seed_id=? AND config_hash=?
                """,
                (campaign_id, architecture_id, scenario_id, seed_id, config_hash),
            ).fetchone()
            if existing is not None:
                if existing["git_commit_sha"] != git_commit_sha or existing[
                    "dependency_versions"
                ] != _json(dependency_versions):
                    raise ValueError("Duplicate experiment has conflicting metadata")
                result = existing["experiment_id"]
            else:
                connection.execute(
                    """
                    INSERT INTO experiments (
                        experiment_id, campaign_id, architecture_id, scenario_id,
                        seed_id, config_hash, git_commit_sha, full_config_json,
                        dependency_versions, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING')
                    """,
                    (
                        experiment_id,
                        campaign_id,
                        architecture_id,
                        scenario_id,
                        seed_id,
                        config_hash,
                        git_commit_sha,
                        config_json,
                        _json(dependency_versions),
                    ),
                )
                self._record(connection, experiment_id)
                result = experiment_id
        self.sync_backup()
        return result

    def get(self, experiment_id: str) -> dict[str, Any]:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM experiments WHERE experiment_id=?", (experiment_id,)
            ).fetchone()
        if row is None:
            raise KeyError(experiment_id)
        return dict(row)

    def start(self, experiment_id: str) -> None:
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE experiments SET status='RUNNING', started_at=?
                   WHERE experiment_id=? AND status='PENDING'""",
                (_now(), experiment_id),
            )
            if result.rowcount != 1:
                raise ValueError("Experiment must be pending")
            self._record(connection, experiment_id)
        self.sync_backup()

    def complete(self, experiment_id: str, dataset: Path, report: Path) -> None:
        evidence = validate_artifacts(dataset, report)
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE experiments
                   SET status='COMPLETED', finished_at=?, dataset_sha256=?,
                       report_sha256=?
                   WHERE experiment_id=? AND status='RUNNING'""",
                (
                    _now(),
                    evidence.dataset_sha256,
                    evidence.report_sha256,
                    experiment_id,
                ),
            )
            if result.rowcount != 1:
                raise ValueError("Experiment must be running")
            self._record(connection, experiment_id)
        self.sync_backup()

    def checkpoint(self, experiment_id: str, state: dict[str, Any]) -> None:
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE experiments SET checkpoint_state=?
                   WHERE experiment_id=? AND status='RUNNING'""",
                (_json(state), experiment_id),
            )
            if result.rowcount != 1:
                raise ValueError("Experiment must be running")
            self._record(connection, experiment_id)
        self.sync_backup()

    def mark_historical(self, experiment_id: str, report_sha256: str) -> None:
        """Record a historical summary without claiming its dataset was verified."""
        with self.connect() as connection:
            result = connection.execute(
                """UPDATE experiments
                   SET status='HISTORICAL_UNVERIFIED', report_sha256=?
                   WHERE experiment_id=? AND status='PENDING'""",
                (report_sha256, experiment_id),
            )
            if result.rowcount:
                self._record(connection, experiment_id)
            else:
                row = connection.execute(
                    "SELECT status, report_sha256 FROM experiments WHERE experiment_id=?",
                    (experiment_id,),
                ).fetchone()
                if (
                    row is None
                    or row["status"] != "HISTORICAL_UNVERIFIED"
                    or row["report_sha256"] != report_sha256
                ):
                    raise ValueError("Historical experiment conflicts with ledger")
        self.sync_backup()
