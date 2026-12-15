import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from v16.integrity.ledger import ExperimentLedger
from v16.integrity.pubsub_durable import DurableInbox


class DurableInboxTests(unittest.TestCase):
    def test_ack_failure_preserves_message_for_redelivery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            inbox = DurableInbox(ledger)

            class FailedSubscriber:
                def acknowledge(self, *, request: dict[str, object]) -> None:
                    raise RuntimeError("ack unavailable")

            with self.assertRaisesRegex(RuntimeError, "ack unavailable"):
                inbox.receive(FailedSubscriber(), "sub", "id", "ack", b"synthetic_test")
            seen = []
            reopened = DurableInbox(ExperimentLedger(ledger.database, ledger.backup))
            self.assertTrue(reopened.process_one(lambda *args: seen.append(args)))
            self.assertEqual(seen, [("sub", "id", b"synthetic_test")])

    def test_commits_before_ack_and_redelivery_is_not_reprocessed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            inbox = DurableInbox(ledger)

            class Subscriber:
                calls = 0

                def acknowledge(self, *, request: dict[str, object]) -> None:
                    with ledger.connect() as connection:
                        row = connection.execute("SELECT status FROM inbox").fetchone()
                    assert row["status"] in ("RECEIVED", "COMPLETED")
                    self.calls += 1

            subscriber = Subscriber()
            inbox.receive(subscriber, "sub", "id", "ack", b"synthetic_test")
            processed = []
            self.assertTrue(inbox.process_one(lambda *args: processed.append(args)))
            inbox.receive(subscriber, "sub", "id", "ack2", b"synthetic_test")
            self.assertFalse(inbox.process_one(lambda *args: processed.append(args)))
            self.assertEqual(len(processed), 1)
            self.assertEqual(subscriber.calls, 2)
            with self.assertRaises(ValueError):
                inbox.receive(subscriber, "sub", "id", "ack3", b"different")
            self.assertEqual(subscriber.calls, 2)

    def test_failure_and_expired_lease_are_recoverable_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger = ExperimentLedger(root / "ledger.db", root / "audit.jsonl")
            inbox = DurableInbox(ledger)

            class Subscriber:
                def acknowledge(self, *, request: dict[str, object]) -> None:
                    pass

            inbox.receive(Subscriber(), "sub", "id", "ack", b"synthetic_test")

            def failing_handler(*args: object) -> None:
                raise RuntimeError("handler failed")

            with self.assertRaisesRegex(RuntimeError, "handler failed"):
                inbox.process_one(failing_handler)
            with ledger.connect() as connection:
                connection.execute(
                    """UPDATE inbox SET status='PROCESSING',
                       lease_token='crashed', lease_until=1"""
                )
            recovered = DurableInbox(ExperimentLedger(ledger.database, ledger.backup))
            seen = []
            with patch("v16.integrity.pubsub_durable.time.time", return_value=2):
                self.assertTrue(recovered.process_one(lambda *args: seen.append(args)))
            self.assertEqual(seen, [("sub", "id", b"synthetic_test")])
