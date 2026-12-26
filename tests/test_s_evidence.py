"""Numerical recommendations require independent receipts and reproducible source text."""

import hashlib
import sqlite3

import pytest

from fnirs_flow.evidence import store as log
from fnirs_flow.evidence.consensus import AdmissionOutcome, decide_consensus
from fnirs_flow.evidence.document_pipeline import source_version_id
from fnirs_flow.evidence.semantic_verifier import EvidenceSpan, SemanticVerdict, SemanticVerificationResult
from fnirs_flow.evidence.snapshots import AutomatedEvidenceWorkspace
from tests.test_automated_evidence_system import TEXT, _segment
from tests.test_evidence_numeric_integrity import check, proposals
from tests.test_evidence_snapshot_guards import write


def test_receipts_for_same_model_family_are_not_independent():
    a, b = proposals()
    seg = _segment()
    b = b.model_copy(update={"model_family": a.model_family.upper()})
    receipt = check(a, seg, "truncated")
    assert any(c.reason_code == "locator_replay_failed" for c in receipt.checks)
    semantic = SemanticVerificationResult(
        verification_run_id="s",
        proposal_id=a.proposal_id,
        verifier_model_family="gamma",
        verifier_model_version="1",
        prompt_sha256="f" * 64,
        verdict=SemanticVerdict.ENTAILED,
        evidence_spans=(EvidenceSpan(segment_id=seg.segment_id, char_start=0, char_end=len(TEXT)),),
        checks={"quote_entails_normalized_claim": SemanticVerdict.ENTAILED},
    )
    result = decide_consensus(
        a, b, check(a, seg, TEXT), check(b, seg, TEXT), semantic, admission_run_id="one", segment_length=len(TEXT)
    )
    assert (
        result.outcome == AdmissionOutcome.QUARANTINED
        and "extractors_not_independent:model_family" in result.reason_codes
    )


def test_parser_version_and_source_are_part_of_identity():
    digest = hashlib.sha256(b"input").hexdigest().encode()
    assert (
        source_version_id("S", b"input", "one") == "srcv-" + hashlib.sha256(b"S\0" + digest + b"\0one").hexdigest()[:24]
    )
    assert source_version_id("S", b"input", "two") != source_version_id("S", b"input", "one")


def test_old_run_id_collision_cannot_overwrite_a_scoped_request(tmp_path):
    db = tmp_path / "ledger.db"
    AutomatedEvidenceWorkspace(db)
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO runs VALUES (?, 'test', 'done', ?, 1,'{}','{}')", [("legacy", "key"), ("new", "test\0key")]
        )
    conn.close()
    AutomatedEvidenceWorkspace(db)
    with sqlite3.connect(db) as conn:
        assert dict(conn.execute("SELECT idempotency_key,run_id FROM runs")) == {"key": "legacy", "test\0key": "new"}
    conn.close()


def test_snapshot_cannot_approve_unverifiable_data(tmp_path):
    store = log.VersionedEvidenceStore(tmp_path / "log")
    assert store.latest_versions() == {}
    with pytest.raises(ValueError, match="not JSON serializable"):
        log._validate_payload_shape(log.EvidenceObjectType.SEGMENT, "seg", dict(segment_id="seg", data={1}))
    store.append(write())
    assert store.latest_versions() == {(log.EvidenceObjectType.SOURCE_DOCUMENT, "S1"): 1}
    active = store.publish_snapshot(input_sha256="7" * 64)
    (store.snapshots_dir / active.snapshot_id / "objects.json").write_text("[]")
    with pytest.raises(ValueError, match="pointer"):
        store.current_snapshot()
    outside = "esnap-" + "1" * 24
    (store.snapshots_dir / outside).symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(KeyError, match="Invalid evidence"):
        store.verify_snapshot(outside)
