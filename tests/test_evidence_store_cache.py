"""Event-log caching regressions for the evidence store."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fnirs_flow.evidence import (
    EvidenceObjectType,
    EvidenceReasonCode,
    EvidenceRole,
    EvidenceWrite,
    VersionedEvidenceStore,
)


def _payload(title: str) -> dict[str, object]:
    return {
        "source_id": "S1",
        "title": title,
        "authors": ["A. Reviewer"],
        "year": 2026,
        "source_type": "paper",
        "identifiers": {"doi": "10.1/example"},
    }


def test_events_are_read_once_until_the_log_changes(tmp_path: Path):
    store = VersionedEvidenceStore(tmp_path / "evidence")
    store.append(
        EvidenceWrite(
            object_type=EvidenceObjectType.SOURCE_DOCUMENT,
            object_id="S1",
            payload=_payload("first"),
            actor_id="curator",
            actor_role=EvidenceRole.CURATOR,
            reason_code=EvidenceReasonCode.CREATED,
            occurred_at=datetime(2026, 8, 28, tzinfo=timezone.utc),
        )
    )
    real_open = Path.open
    reads: list[Path] = []

    def counting_open(self, *args, **kwargs):
        if self == store.events_path:
            reads.append(self)
        return real_open(self, *args, **kwargs)

    with patch.object(Path, "open", counting_open):
        assert len(store.events()) == 1
        assert len(store.events()) == 1
        store.append(
            EvidenceWrite(
                object_type=EvidenceObjectType.SOURCE_DOCUMENT,
                object_id="S1",
                payload=_payload("second"),
                actor_id="curator",
                actor_role=EvidenceRole.CURATOR,
                reason_code=EvidenceReasonCode.CORRECTED,
                expected_version=1,
            )
        )
        assert len(store.events()) == 2

    assert len(reads) == 2
