"""Publication must preserve the lineage, version and verified snapshot pointer."""

import json
import runpy
import sys
from types import SimpleNamespace

import pytest

from fnirs_flow.evidence import migration
from fnirs_flow.evidence import store as log
from fnirs_flow.evidence.snapshots import SnapshotController
from tests.test_evidence_store_v2 import _source_payload


def write(**changes):
    request = dict(
        object_type=log.EvidenceObjectType.SOURCE_DOCUMENT,
        object_id="S1",
        payload=_source_payload(),
        actor_id="curator",
        actor_role=log.EvidenceRole.CURATOR,
        reason_code=log.EvidenceReasonCode.CREATED,
    )
    return log.EvidenceWrite(**{**request, **changes})


@pytest.fixture
def store(tmp_path):
    return log.VersionedEvidenceStore(tmp_path / "evidence")


def test_windows_release_on_write_failure(tmp_path, monkeypatch):
    actions = []
    monkeypatch.setitem(
        sys.modules, "msvcrt", SimpleNamespace(LK_LOCK=1, LK_UNLCK=2, locking=lambda fd, k, n: actions.append((k, n)))
    )
    monkeypatch.setattr(log, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ValueError), log._process_lock(tmp_path / ".lock"):
        raise ValueError("aborted")
    assert actions == [(1, 1), (2, 1)]


def test_invalid_writes_leave_log_unmodified(store):
    for bad in [write(object_id="S2"), write(action=log.EvidenceEventAction.TOMBSTONE)]:
        with pytest.raises(ValueError):
            store.append(bad)
    with pytest.raises(PermissionError):
        store.append(write(object_type=log.EvidenceObjectType.INDEPENDENCE_CLUSTER))
    assert not store.events()
    event = store.append(write())
    store.events_path.write_text("\n" + store.events_path.read_text() + "\n")
    assert store.events() == [event]


def test_qa_revalidates_archived_automated_claim_lineage(store, monkeypatch):
    # Legacy events can predate the current contract validator.
    claim = dict(
        object_type=log.EvidenceObjectType.EVIDENCE_CLAIM.value,
        object_id="c",
        lineage=[],
        deleted=False,
        payload=dict(automated=True, proposal_ids=["a", "b"], admission_run_id="run"),
    )
    monkeypatch.setattr(store, "materialize", lambda: [claim])
    qa = store.build_qa_report(input_sha256="b" * 64)
    assert not qa.passed and set(qa.errors) == {
        "missing_automated_lineage:c:deterministic_verification_id",
        "missing_automated_lineage:c:semantic_verification_id",
    }


def test_verified_snapshot_activation_and_replay(store):
    store.append(write())
    kwargs = dict(input_sha256="2" * 64, release_gate_passed=True)
    with pytest.raises(ValueError, match="attestation"):
        store.publish_snapshot(**kwargs)
    kwargs.update(slot_id="filtering_slot", benchmark_version="v", release_metrics_sha256="a" * 64, activate=False)
    first = store.publish_snapshot(**kwargs)
    assert first == store.publish_snapshot(**kwargs)
    ctrl = SnapshotController(store)
    assert ctrl.activate(first.snapshot_id) == first
    other = store.publish_snapshot(**dict(kwargs, input_sha256="3" * 64))
    ctrl.activate(other.snapshot_id)
    assert store.current_snapshot() == other
    assert ctrl.rollback(first.snapshot_id) == first
    assert store.current_snapshot() == first
    assert ctrl.qa(first.snapshot_id)["errors"] == []


def test_bad_attestation_digest_does_not_enable_activation(store):
    store.append(write())
    with pytest.raises(ValueError):
        store.publish_snapshot(
            input_sha256="1" * 64,
            slot_id="filtering_slot",
            benchmark_version="v",
            release_gate_passed=True,
            release_metrics_sha256="not-a-digest",
        )


@pytest.mark.parametrize("failure", ["missing", "id", "hash", "file", "pointer"])
def test_incomplete_snapshots_cannot_be_used(store, failure):
    store.append(write())
    snapshot = store.publish_snapshot(input_sha256="1" * 64)
    sid = snapshot.snapshot_id
    folder = store.snapshots_dir / sid
    manifest = folder / "manifest.json"
    if failure == "missing":
        manifest.unlink()
        for access in [store.verify_snapshot, store.rollback]:
            with pytest.raises(KeyError, match="Unknown"):
                access(sid)
        return
    if failure == "pointer":
        store.current_path.write_text(snapshot.model_copy(update={"status": "rejected"}).model_dump_json())
        with pytest.raises(ValueError, match="published"):
            store.current_snapshot()
        return
    if failure == "file":
        (folder / "objects.json").unlink()
    else:
        change = {"snapshot_id": "esnap-" + "b" * 24} if failure == "id" else {"manifest_sha256": "0" * 64}
        manifest.write_text(snapshot.model_copy(update=change).model_dump_json())
    with pytest.raises(ValueError):
        store.verify_snapshot(sid)


def test_migration_cli_and_repair_report(store, tmp_path, monkeypatch):
    library = tmp_path / "in"
    library.mkdir()
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["migration", str(library), "--store", str(store.root), "--report", str(report)])
    monkeypatch.delitem(sys.modules, "fnirs_flow.evidence.migration", raising=False)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("fnirs_flow.evidence.migration", run_name="__main__")
    assert exc.value.code == 0 and json.loads(report.read_text())["total_input"] == 0
    (library / "sources.csv").write_text("source_id,title\n,no_identifier\ns,study\n")
    (library / "atom_evidence_links.csv").write_text("evidence_id,source_id\na,s\na,s\n,s\n")
    result = migration.migrate_legacy_csv(library, store, dry_run=False)
    assert result.conserved and result.total_input == 3 and result.link_events_written == 1
    assert result.status_counts["duplicate"] == result.status_counts["quarantined"] == 1
    qa = store.build_qa_report(input_sha256=result.input_sha256)
    assert "legacy_links_present_without_reviewed_claims" in qa.warnings and qa.missing_field_counts


def test_row_conservation_verified_before_commit(store, tmp_path, monkeypatch):
    (tmp_path / "sources.csv").write_text("source_id,title\ns,study\n")
    (tmp_path / "atom_evidence_links.csv").write_text("evidence_id,source_id\na,s\n")
    monkeypatch.setattr(migration.EvidenceMigrationReport, "conserved", property(lambda _: False))
    with pytest.raises(RuntimeError, match="conservation"):
        migration.migrate_legacy_csv(tmp_path, store, dry_run=False)
    assert not store.events()


def test_ambiguous_sources_are_not_resolved_by_input_order(store, tmp_path):
    (tmp_path / "sources.csv").write_text("source_id,title\ns,first\ns,second\n")
    with pytest.raises(ValueError, match="source_id"):
        migration.migrate_legacy_csv(tmp_path, store, dry_run=False)
    assert not store.events()
