"""Read receipts, outputs and failure paths on actual transactional projects."""

import zipfile
from unittest.mock import Mock

import pytest

from fnirs_flow.infrastructure import transaction as tx
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_bundle_recovery_guards import fileset
from tests.test_transaction_authority import project  # noqa: F401


def test_compiled_files_require_checksum_validation(tmp_path):
    store = ProjectStore(tmp_path / "store")
    key = "outputs/compiled/plan.json"
    path = fileset(store._bundles, {key: b'{"rate":10}'})

    store.ensure_project_loaded("demo")

    def read():
        return store.read_committed_outputs("demo", "compiled", ("plan.json",))

    assert read()[1]["plan.json"]["rate"] == 10
    with zipfile.ZipFile(path) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, b'{"rate":90}' if name == key else data)
    assert store.get_bundle_status("demo")["integrity_status"] == "failed"
    assert read() is None
    path.write_bytes(b"damaged")
    assert store._read_committed_metadata("demo") is None
    assert read() is None


def test_migrate_legacy_and_remove_old_binding(tmp_path):
    store = ProjectStore(tmp_path / "store")
    fileset(store._bundles, {"notes.txt": b"source"}, version="1.0.0")
    store.migrate_legacy_bundle("demo")
    assert store.get_bundle_status("demo")["revision"] == 2
    store._uri_bindings.bind("study", tmp_path)
    store.unbind_dataset("study")
    assert not store._uri_bindings.has_binding("study")


def test_recovery_cannot_delete_staging_without_lease(tmp_path, monkeypatch):
    stage = tmp_path / "staging"
    directory = stage / "demo-abc"
    directory.mkdir(parents=True)
    registry = tx.get_lock_registry(tmp_path / ".locks")
    monkeypatch.setattr(registry, "acquire_write", Mock(side_effect=OSError("busy")))
    assert tx.recover_staging_directories(stage) == 0 and directory.exists()


def test_commit_is_authoritative_even_if_metadata_cache_fails(project, monkeypatch, caplog):  # noqa: F811
    store, pid = project
    monkeypatch.setattr(store, "record_committed_metadata", Mock(side_effect=OSError("busy")))
    before = store.get_bundle_status(pid)["revision"]
    with tx.ProjectTransaction(store, pid, "edit") as submit:
        submit.commit()
    assert store.get_bundle_status(pid)["revision"] == before + 1
    assert "metadata refresh failed" in caplog.text


def test_rollback_cleanup_cannot_mask_processing_error(project, monkeypatch, caplog):  # noqa: F811
    store, pid = project
    before = store.get_package_path(pid).read_bytes()
    with pytest.raises(ValueError, match="invalid beta"), tx.ProjectTransaction(store, pid, "edit") as editor:
        registry = tx.get_lock_registry(editor._base_dir / ".locks")
        release = registry.release_write

        def noisy(*args, **kwargs):
            release(*args, **kwargs)
            raise OSError("busy")

        monkeypatch.setattr(registry, "release_write", noisy)
        monkeypatch.setattr(tx.shutil, "rmtree", Mock(side_effect=OSError("busy")))
        raise ValueError("invalid beta")
    assert "Could not clean up" in caplog.text and "Error releasing lock" in caplog.text
    assert store.get_package_path(pid).read_bytes() == before


def test_failed_delayed_flow_is_not_committed(project, monkeypatch, caplog):  # noqa: F811
    store, pid = project
    before = store.get_package_path(pid).read_bytes()
    store._debounce_delay = 60
    store.update_flow(pid, {"flow_id": "edited"}, debounce=True)
    timer = store._debounce_timers[pid]
    timer.cancel()
    monkeypatch.setattr(store._bundles, "save_from_staging", Mock(side_effect=OSError("full")))
    timer.function()
    assert pid not in store._debounce_timers and "Delayed Flow save failed" in caplog.text
    assert store.get_package_path(pid).read_bytes() == before
