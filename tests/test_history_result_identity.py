"""A history comparison must identify each changed analysis input."""

import pytest

from fnirs_flow.history import errors
from fnirs_flow.history.canonical import compute_commit_id
from fnirs_flow.history.diff import compute_flow_diff
from fnirs_flow.history.memory_store import MemoryHistoryStore
from fnirs_flow.history.migration import migrate_snapshots_to_history
from fnirs_flow.history.models import DesignCommit, HistoryState
from fnirs_flow.history.service import HistoryService
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore
from fnirs_flow.infrastructure.concurrency import try_open_file_lock


@pytest.fixture(params=[MemoryHistoryStore, ZipJsonHistoryStore])
def backend(request, tmp_path):
    return request.param() if request.param is MemoryHistoryStore else request.param(tmp_path)


def test_graph_comparison_distinguishes_values_and_presence():
    a = dict(id="n", settings={"filter": False}, label="same")
    e = dict(id="e", source="a", target="b")
    before = dict(nodes=[a, {"id": "removed"}], edges=[e, dict(e, id="discard")], threshold=None)
    after = dict(nodes=[dict(a, settings={"filter": 0})], edges=[dict(e, target="updated")])
    changes = compute_flow_diff(before, after)
    assert {(c.kind, c.node_id, c.edge_id, c.path) for c in changes if c.path} == {
        ("node_changed", "n", None, "settings"),
        ("edge_changed", None, "e", "target"),
        ("flow_changed", None, None, "threshold"),
    }
    assert {c.node_id for c in changes if c.kind == "node_removed"} == {"removed"}
    assert {c.edge_id for c in changes if c.kind == "edge_removed"} == {"discard"}


@pytest.mark.parametrize("key", ["nodes", "edges"])
def test_duplicate_identity_does_not_hide_a_change(key):
    with pytest.raises(ValueError, match="Duplicate"):
        compute_flow_diff(
            {key: [dict(id="same", offset=1), dict(id="same", offset=0)]}, {key: [dict(id="same", offset=0)]}
        )


def test_history_reference_lifecycle_and_detached_commit(backend):
    svc = HistoryService(backend)
    root = svc.initialize({"nodes": []})
    assert svc.initialize({"nodes": [{"id": "ignored"}]}) == root
    with pytest.raises(errors.CommitNotFound):
        svc.create_branch("invalid", "f" * 64)
    with pytest.raises(errors.BranchNotFound):
        svc.delete_branch("unknown")
    with pytest.raises(errors.BranchNotFound):
        svc.rename_branch("unknown", "alternate")
    svc.create_branch("backup")
    assert not svc.rename_branch("backup", "saved").is_current
    assert backend.list_commits("saved")[0].commit_id == root
    assert backend.list_commits("unknown") == []
    svc.checkout(root)
    change = svc.commit({"nodes": [{"id": "n"}]})
    assert backend.get_state().refs.heads == {"main": root, "saved": root}
    assert backend.list_commits()[0].commit_id == change
    assert backend.list_commits(offset=1)[0].commit_id == root


def test_empty_head_and_missing_commit_are_distinct(backend):
    if isinstance(backend, MemoryHistoryStore):
        assert backend.list_commits() == []
    backend.initialize(HistoryState())
    assert backend.list_commits() == []
    state = backend.get_state()
    state.head.commit_id = "f" * 64
    backend.save_state(state)
    with pytest.raises(errors.CommitNotFound):
        backend.list_commits()


def test_merge_walk_reports_shared_ancestor_once(backend):
    svc = HistoryService(backend)
    root = svc.initialize({})
    left = svc.commit({"a": 1})
    svc.checkout(root)
    right = svc.commit({"a": 2})
    merge = DesignCommit(parents=[left, right], design_object_id=backend.get_commit(root).design_object_id)
    merge.commit_id = compute_commit_id(merge.model_dump(exclude={"commit_id"}))
    backend.put_commit(merge, merge.commit_id)
    state = backend.get_state()
    state.head.commit_id = merge.commit_id
    backend.save_state(state)
    assert [e.commit_id for e in backend.list_commits()] == [merge.commit_id, left, right, root]


def test_store_checks_existing_content_and_lease(tmp_path):
    storage = ZipJsonHistoryStore(tmp_path)
    root = HistoryService(storage).initialize({"nodes": []})
    commit = storage.get_commit(root)
    oid = commit.design_object_id
    obj = storage.get_object(oid)
    storage.put_object(obj, oid)
    storage.put_commit(commit, root)
    with try_open_file_lock(tmp_path / ".locks/design-history-state.lease"), pytest.raises(errors.BranchHeadConflict):
        storage.save_state(storage.get_state())
    storage._object_path(oid).write_text("{}")
    storage._commit_path(root).write_text("{}")
    for action in (
        lambda: storage.get_object(oid),
        lambda: storage.put_object(obj, oid),
        lambda: storage.get_commit(root),
    ):
        with pytest.raises(errors.HistoryHashMismatch):
            action()


def test_snapshot_deduplication_reuses_current_object(backend):
    service = HistoryService(backend)
    original = {"nodes": []}
    root = service.initialize(original)
    assert migrate_snapshots_to_history(service, [{"flow": None}]).snapshots_skipped == 1
    assert service.get_head_commit().commit_id == root
    service.commit({"nodes": [{"id": "temporary"}]})
    report = migrate_snapshots_to_history(service, [{"flow": original}], current_flow=original)
    assert report.objects_deduplicated == 1
    assert service.get_head_commit().semantic_flow_hash == backend.get_commit(root).semantic_flow_hash


def test_snapshot_import_does_not_move_main_when_detached(backend):
    svc = HistoryService(backend)
    root = svc.initialize({"nodes": []})
    latest = svc.commit({"nodes": [{"id": "main"}]})
    svc.checkout(root)
    report = migrate_snapshots_to_history(svc, [{"flow": {"nodes": []}}], current_flow={"nodes": [{"id": "other"}]})
    assert report.success
    assert backend.get_state().refs.heads["main"] == latest
    assert backend.get_state().head.mode == "detached"
