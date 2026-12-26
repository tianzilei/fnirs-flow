import json
from types import SimpleNamespace

import pytest

from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.store import read, write
from fnirs_flow.infrastructure.transaction import ProjectBundleError, ProjectTransaction

FLOW = {"flow_id": "trial", "nodes": [], "edges": []}


@pytest.fixture
def project(tmp_path):
    store = ProjectStore(tmp_path / "store")
    return store, store.create("study").id


def test_missing_project_does_not_materialize(tmp_path):
    store = ProjectStore(tmp_path)
    pid = "absent"
    for read_action in (
        store.get_bundle_status,
        store.get_flow,
        store.get_flow_state,
        store.get_saved_flow_validation,
        store.get_draft_source,
        store.get_draft,
        store.get_recommendation_decision,
        store.confirm_draft,
        store.create_snapshot,
    ):
        assert read_action(pid) is None
    for listing in (store.get_project_snapshots, store.get_version_history):
        assert listing(pid) == []
    assert store.set_bundle_revision_label(pid, 1, "trial") is None
    assert store.restore_bundle_revision(pid, 1, base_revision=0) is None
    assert store.save_flow_versioned(pid, FLOW, "old") is None
    assert not store.update_flow(pid, FLOW)
    assert not store.save_draft(pid, FLOW)
    assert not store.discard_draft(pid, check=lambda _: None)
    with pytest.raises(KeyError):
        store.save_recommendation_decision(pid, {"decision_id": "one"})
    with pytest.raises(KeyError):
        store._project_bindings(pid)
    store.update_state(pid, done=True)
    store.commit_project(pid, reason="nothing")
    assert store.list_dataset_bindings() == {} and not store.get_package_path(pid).exists()


def test_invalid_creation_and_snapshot_guards(project):
    store, pid = project
    for name in ("  ", "a" * 257):
        with pytest.raises(ValueError):
            store.create(name)
    for key in ("absent", pid):
        with pytest.raises(write.ProjectCreationConflictError):
            store._verified_created_project(key, "other")
    assert store.create_snapshot(pid) is None
    assert not store.discard_draft(pid, check=lambda _: None)


def test_history_and_draft_operations_share_one_commit(project):
    store, pid = project
    base = store.read_current_revision(pid)
    with ProjectTransaction(store, pid, "edit") as tx:
        assert store.get_bundle_status(pid)["busy_operation"] == "edit"
        root = store.initialize_design_history(pid)
        assert store.create_design_branch(pid, "trial")["commit_id"] == root
        store.rename_design_branch(pid, "trial", "edited")
        store.switch_design_branch(pid, "edited")
        assert store.save_draft(pid, FLOW)
        assert store.discard_draft(pid, check=lambda f: f["flow_id"])
        assert store.save_draft(pid, FLOW)
        draft, _ = store.confirm_draft(pid)
        assert draft == FLOW
        new = store.commit_design(pid, "changed")
        assert new != root
        store.switch_design_branch(pid, "main")
        store.delete_design_branch(pid, "edited")
        store._persist(pid)
        assert store.read_current_revision(pid) == base
        tx.commit()
    assert store.read_current_revision(pid) == base + 1
    assert store.get_design_head(pid)["commit_id"] == root


def test_nested_snapshot_import_does_not_publish_early(project):
    store, pid = project
    assert store.migrate_snapshots_to_history(pid)["success"]
    rev = store.read_current_revision(pid)
    with ProjectTransaction(store, pid, "edit"):
        assert store.migrate_snapshots_to_history(pid)["success"]
    assert store.read_current_revision(pid) == rev


def test_local_resolution_never_uses_another_dataset_when_pinned(project, tmp_path):
    store, pid = project
    global_root = tmp_path / "other"
    global_root.mkdir()
    store._uri_bindings.bind("study", global_root)
    parent = tmp_path / "data"
    (parent / "set").mkdir(parents=True)
    store.set_project_data_root(pid, str(parent))
    filename = store.get_output_dir(pid) / "compiled" / read.DATA_WORKSPACE_FILE
    filename.parent.mkdir(parents=True, exist_ok=True)
    for folder, expected in [("set", parent / "set"), ("missing", None), ("../other", None)]:
        filename.write_text(json.dumps(dict(dataset_id="study", dataset_path=folder)))
        assert store.list_dataset_bindings(project_id=pid).get("study") == expected
    key = "workspace-" + "a" * 64
    filename.write_text(json.dumps(dict(dataset_id="study", binding_key=key)))
    assert store.get_dataset_binding("study", project_id=pid) is None
    store._project_bindings(pid).bind(key, parent / "set")
    assert store.list_dataset_bindings(project_id=pid) == {"study": parent / "set"}


def test_decision_identity_survives_reopening(project):
    store, pid = project
    first = {"decision_id": "first", "weights": [1, 2]}
    saved = store.save_recommendation_decision(pid, first)
    saved["weights"][0] = 88
    first["weights"][1] = 77
    assert store.get_recommendation_decision(pid)["weights"] == [1, 2]
    with pytest.raises(ValueError, match="already exists"):
        store.save_recommendation_decision(pid, first)
    next_decision = {"decision_id": "second", "rules_version": "2"}
    with ProjectTransaction(store, pid, "edit") as tx:
        store.save_recommendation_decision(pid, SimpleNamespace(model_dump=lambda mode: next_decision.copy()))
        tx.commit()
    other = ProjectStore(store._base_dir)
    assert other.get_recommendation_decision(pid) == next_decision
    assert other.get_recommendation_decision(pid, "absent") is None
    assert other.get_recommendation_decision(pid, "first")["weights"] == [1, 2]
    assert json.loads((other.get_output_dir(pid) / "recommendation_decision.json").read_text()) == next_decision


@pytest.mark.parametrize(
    "invalid,exception",
    [
        (object(), TypeError),
        ({}, ValueError),
        ({"decision_id": "   "}, ValueError),
        ({"decision_id": "one", "score": float("nan")}, ValueError),
    ],
)
def test_invalid_recommendation_does_not_commit(project, invalid, exception):
    store, pid = project
    rev = store.read_current_revision(pid)
    with pytest.raises(exception):
        store.save_recommendation_decision(pid, invalid)
    assert store.read_current_revision(pid) == rev


def test_recommendation_does_not_survive_failed_refresh(project, monkeypatch):
    store, pid = project
    store.save_recommendation_decision(pid, {"decision_id": "one"})
    monkeypatch.setattr(store, "ensure_project_loaded", lambda *a, **kw: False)
    assert not store.update_flow(pid, FLOW, debounce=True, allow_read_only=True)
    assert store.get_recommendation_decision(pid) is None


def test_evicted_project_after_load_is_unavailable(project, monkeypatch):
    store, pid = project
    monkeypatch.setattr(store, "ensure_project_loaded", lambda _: True)
    store._projects.clear()
    assert store.get_flow(pid) is None


@pytest.mark.parametrize("meta", [None, {"id": "different"}])
def test_materialization_refuses_wrong_metadata(project, monkeypatch, tmp_path, meta):
    store, pid = project
    if meta:
        (tmp_path / "project.json").write_text(json.dumps(meta))
    monkeypatch.setattr(store._bundles, "extract_verified", lambda _: tmp_path)
    assert not store._materialize_revision(pid, 99)


def test_restore_never_substitutes_current_flow_for_missing_payload(project, monkeypatch):
    store, pid = project
    rev = store.read_current_revision(pid)

    def incomplete(project, revision, target):
        (target / "project.json").unlink()

    monkeypatch.setattr(store, "extract_retained_project", incomplete)
    with pytest.raises(ProjectBundleError):
        store.restore_bundle_revision(pid, rev, base_revision=rev)
    assert store.read_current_revision(pid) == rev


def test_direct_save_recovers_evicted_workspace(project):
    store, pid = project
    (store._bundles.workspace_path(pid) / "project.json").unlink()
    store._persist(pid)
    assert store._bundles.read_project_metadata(pid)["name"] == "study"


@pytest.mark.parametrize("conflict", [False, True])
def test_replaced_timer_keeps_newer_pending_edit(project, monkeypatch, conflict):
    store, pid = project
    rev = store.read_current_revision(pid)
    monkeypatch.setattr(
        write.threading, "Timer", lambda delay, cb: SimpleNamespace(start=lambda: None, cancel=lambda: None, fire=cb)
    )
    assert store.update_flow(pid, FLOW, debounce=True, allow_read_only=True)
    first = store._debounce_timers[pid]
    assert store.update_flow(pid, dict(FLOW, flow_id="later"), debounce=True)
    latest = store._debounce_timers[pid]
    if conflict:
        ProjectStore(store._base_dir).update_state(pid, newer=True)
    first.fire()
    assert store._debounce_timers[pid] is latest
    latest.fire()
    assert pid not in store._debounce_timers
    assert store.read_current_revision(pid) == rev + 1
    flow, _ = store.get_flow_state(pid)
    assert flow.get("flow_id") == (None if conflict else "later")


def test_unpinned_legacy_binding_still_resolves(project, tmp_path):
    store, pid = project
    store._uri_bindings.bind("d", tmp_path)
    assert store.get_dataset_binding("d", project_id=pid, workspace_settings={"dataset_id": "d"}) == tmp_path
    assert store.get_dataset_binding("d", project_id=pid, legacy_fallback=False) is None


def test_workspace_identity_changed_after_verification(project, monkeypatch, tmp_path):
    store, pid = project
    (tmp_path / "project.json").write_text('{"id":"other"}')
    monkeypatch.setattr(store._bundles, "extract_verified", lambda _: tmp_path)
    assert store._bundles.load_all(lazy=False)[pid]["integrity_status"] == "failed"
