from __future__ import annotations

from datetime import UTC, datetime, timedelta

from autolist.core.state_store import ProcessedMessages
from tests.fakes.firestore import FakeFirestore

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_a_claim_carries_an_expiry_for_the_ttl_policy() -> None:
    """DEV 01.12.2026: processed-message records are deleted by a Firestore TTL policy."""
    db = FakeFirestore()
    processed = ProcessedMessages(db, keep_days=90)
    assert processed.claim("m1", T0, "seen")
    doc = db.collection("processed_messages").document("m1").get().to_dict()
    assert doc["expire_at"] == T0 + timedelta(days=90)
    assert not processed.claim("m1", T0, "seen")  # a duplicate is still refused
