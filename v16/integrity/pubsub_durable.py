"""Durable inbox for a separately operated Pub/Sub pull worker."""

import math
import time
import uuid
from collections.abc import Callable
from typing import Protocol

from v16.integrity.ledger import ExperimentLedger


class Subscriber(Protocol):
    def acknowledge(self, *, request: dict[str, object]) -> object: ...


class DurableInbox:
    """Persist before ack; handlers must tolerate at-least-once execution."""

    def __init__(self, ledger: ExperimentLedger) -> None:
        self.ledger = ledger
        with ledger.connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS inbox (
                    subscription TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    status TEXT NOT NULL,
                    lease_token TEXT,
                    lease_until REAL,
                    PRIMARY KEY(subscription, message_id)
                )"""
            )

    def receive(
        self,
        subscriber: Subscriber,
        subscription: str,
        message_id: str,
        ack_id: str,
        payload: bytes,
    ) -> None:
        if not subscription or not message_id or not ack_id:
            raise ValueError("Subscription, message ID and ack ID are required")
        with self.ledger.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT payload FROM inbox WHERE subscription=? AND message_id=?",
                (subscription, message_id),
            ).fetchone()
            if row is not None and row["payload"] != payload:
                raise ValueError("Conflicting payload for existing message ID")
            if row is None:
                connection.execute(
                    """INSERT INTO inbox(subscription, message_id, payload, status)
                       VALUES (?, ?, ?, 'RECEIVED')""",
                    (subscription, message_id, payload),
                )
        subscriber.acknowledge(
            request={"subscription": subscription, "ack_ids": [ack_id]}
        )

    def process_one(
        self, handler: Callable[[str, str, bytes], None], lease_seconds: float = 300
    ) -> bool:
        if not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("Lease must be positive")
        token = uuid.uuid4().hex
        now = time.time()
        with self.ledger.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """SELECT * FROM inbox WHERE status='RECEIVED'
                   OR (status='PROCESSING' AND lease_until <= ?)
                   ORDER BY rowid LIMIT 1""",
                (now,),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                """UPDATE inbox SET status='PROCESSING', lease_token=?, lease_until=?
                   WHERE subscription=? AND message_id=?""",
                (token, now + lease_seconds, row["subscription"], row["message_id"]),
            )
        try:
            handler(row["subscription"], row["message_id"], row["payload"])
        except Exception:
            with self.ledger.connect() as connection:
                connection.execute(
                    """UPDATE inbox SET status='RECEIVED', lease_token=NULL, lease_until=NULL
                       WHERE subscription=? AND message_id=? AND lease_token=?""",
                    (row["subscription"], row["message_id"], token),
                )
            raise
        with self.ledger.connect() as connection:
            updated = connection.execute(
                """UPDATE inbox SET status='COMPLETED', lease_token=NULL, lease_until=NULL
                   WHERE subscription=? AND message_id=? AND lease_token=?""",
                (row["subscription"], row["message_id"], token),
            )
            if updated.rowcount != 1:
                raise RuntimeError("Message lease was lost before completion")
        return True
