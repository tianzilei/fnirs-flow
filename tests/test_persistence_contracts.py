"""Persistence contracts across failed writes, concurrent edits and repeated imports."""
import asyncio
import json
import zipfile

import pytest

from fnirs_flow.api.routers import dependencies
from fnirs_flow.application.package_imports import import_project_package
from fnirs_flow.dependencies import policies
from fnirs_flow.domain.errors import ProjectRevisionConflictError
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import import_package
from fnirs_flow.exporters.package_verifier import verify_package
from fnirs_flow.infrastructure import project_bundle
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction
from fnirs_flow.infrastructure.uri import URIBindingStore
from tests.package_inputs import write_package_inputs


def test_approval_published_only_after_commit(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    pid = store.create("Approval").id
    policy = policies.InstallPolicyManager()
    plan = dict(plan_id="example", flow_id="flow", requires_user_approval=True, revision=1)
    with store.write_transaction(pid, "plan") as tx:
        compiled = tx.output_dir / "compiled"
        compiled.mkdir(parents=True, exist_ok=True)
        (compiled / "dependency_plan.json").write_text(json.dumps(plan))
        tx.commit()
    monkeypatch.setattr(dependencies, "_store", lambda: store)
    monkeypatch.setattr(dependencies, "_find_plan", lambda key: (plan, pid))
    monkeypatch.setattr(policies, "get_policy_manager", lambda: policy)

    def fail(self):
        raise OSError("unavailable")

    with monkeypatch.context() as m:
        m.setattr(ProjectTransaction, "commit", fail)
        with pytest.raises(OSError, match="unavailable"):
            asyncio.run(dependencies._record_approval("example"))
    assert not policy.is_approved("example:1")
    assert not (store.get_output_dir(pid) / "compiled/approval_record.json").exists()
    asyncio.run(dependencies._record_approval("example"))
    assert policy.is_approved("example:1")


@pytest.mark.parametrize("project_layout", [True, False])
def test_reimport_replaces_old_results_and_preserves_prior_version(tmp_path, project_layout):
    def build(name):
        src = tmp_path / name
        write_package_inputs(src / "compiled")
        flow = dict(schema_version="0.4.0", flow_id=name, flow_atoms=[], edges=[])
        (src / "compiled/flow.json").write_text(json.dumps(flow))
        folder = src / "derivatives/qc"
        folder.mkdir(parents=True)
        (folder / f"{name}.csv").write_text("channel,metric\nch1,2\n")
        return export_package(src, tmp_path / f"{name}.zip")

    one, two = build("one"), build("two")
    if project_layout:
        store = ProjectStore(tmp_path / "store")
        pid = store.create("Package").id
        with store.write_transaction(pid, "old_result") as tx:
            result = tx.output_dir / "derivatives/qc/old.csv"
            result.parent.mkdir(parents=True)
            result.write_text("channel,metric\nch9,999\n")
            tx.commit()
        import_project_package(store, pid, one)
        import_project_package(store, pid, two)
        active = store.get_output_dir(pid)
        assert store.get_flow(pid)["flow_id"] == "two"
    else:
        active = tmp_path / "direct"
        import_package(one, active)
        result = import_package(two, active)
        assert result["previous_output_dir"]
    assert [path.name for path in active.rglob("qc/*.csv")] == ["two.csv"]
    package = export_package(active, tmp_path / "again.zip")
    assert verify_package(package).valid
    with zipfile.ZipFile(package) as archive:
        assert [name for name in archive.namelist() if "qc/" in name] == ["derivatives/qc/two.csv"]


def test_binding_updates_merge_stale_views(tmp_path):
    left, right = URIBindingStore(tmp_path), URIBindingStore(tmp_path)
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    left.bind("a", tmp_path / "old")
    right.bind("b", tmp_path / "new")
    assert set(URIBindingStore(tmp_path).list_bindings()) == {"a", "b"}


def test_post_commit_cleanup_never_descends_into_another_transaction(tmp_path):
    store = ProjectStore(tmp_path)
    first, second = store.create("First"), store.create("Second")
    foreign = store._bundles.workspace_path(second.id) / "._other"
    staging = tmp_path / ".staging" / "other" / "._active"
    staging.parent.mkdir(parents=True, exist_ok=True)
    for path in (foreign, staging):
        path.write_bytes(b"another writer")
    store.commit_project(first.id, reason="save")
    with store.write_transaction(first.id, "update") as tx:
        store.update_flow(first.id, dict(flow_id="updated"))
        tx.commit()
    for path in (foreign, staging):
        assert path.read_bytes() == b"another writer"


def test_post_commit_cleanup_preserves_success_and_stale_restore_conflicts(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path)
    pid = store.create("Cleanup").id
    initial = store.read_current_revision(pid)
    original = project_bundle.remove_macos_metadata_paths

    def cleanup(path):
        if path == store._bundles.workspace_path(pid) and store.read_current_revision(pid) > initial:
            raise OSError("failed cleanup")
        return original(path)

    with store.write_transaction(pid, "new") as tx:
        store.update_flow(pid, dict(flow_id="saved"))
        with monkeypatch.context() as m:
            m.setattr(project_bundle, "remove_macos_metadata_paths", cleanup)
            tx.commit()
    latest = ProjectStore(tmp_path)
    assert latest.read_current_revision(pid) == initial + 1
    assert latest.get_flow(pid)["flow_id"] == "saved"
    with pytest.raises(ProjectRevisionConflictError):
        store.restore_bundle_revision(pid, initial, base_revision=initial)
    assert ProjectStore(tmp_path).get_flow(pid)["flow_id"] == "saved"
