"""The active writer alone may publish the expected revision."""

import errno
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from fnirs_flow.history.errors import BranchHeadConflict
from fnirs_flow.infrastructure import concurrency as locks
from fnirs_flow.infrastructure import transaction as tx
from fnirs_flow.infrastructure.project_store import ProjectStore


@pytest.fixture
def project(tmp_path):
    store = ProjectStore(tmp_path / "store")
    return store, store.create("study").id


def test_pending_history_must_not_match_an_existing_head(project):
    store, pid = project
    with (
        pytest.raises(BranchHeadConflict),
        tx.ProjectTransaction(store, pid, reason="edit", expected_head_commit_id="abc"),
    ):
        pytest.fail("Absent history cannot satisfy a known head.")


def test_owner_and_head_conditions_are_rechecked(project, monkeypatch):
    store, pid = project
    root = store.initialize_design_history(pid)
    rev = store._bundles.read_current_revision(pid)
    pending = tx.ProjectTransaction(store, pid, reason="edit", expected_head_commit_id=root, base_revision=rev)
    with pending:
        with store.lock_project(pid, "read"):
            assert pending.owns_current_thread()
        with monkeypatch.context() as m:
            m.setattr(store._bundles, "read_current_revision", lambda _: rev + 1)
            with pytest.raises(tx.ProjectRevisionConflictError):
                pending.commit()
        assert pending.commit()["revision"] == rev + 1
        with pytest.raises(tx.ProjectTransactionError):
            pending.commit()


def test_foreign_thread_cannot_publish(project):
    store, pid = project
    original = store._bundles.read_current_revision(pid)
    with tx.ProjectTransaction(store, pid, reason="draft") as pending, ThreadPoolExecutor(1) as pool:
        with pytest.raises(tx.ProjectTransactionError):
            pool.submit(pending.commit).result(timeout=4)
    assert store._bundles.read_current_revision(pid) == original


def test_transaction_lifecycle_guards(project, monkeypatch):
    store, pid = project
    pending = tx.ProjectTransaction(store, pid, reason="edit")
    for action in [
        lambda: pending.output_dir,
        lambda: pending.staging_dir,
        pending.commit,
        pending.discard_changes,
        pending._check_expected_head,
    ]:
        with pytest.raises(tx.ProjectTransactionError):
            action()
    with pending:
        with monkeypatch.context() as m:
            m.setattr(pending, "_cleanup_staging", lambda: None)
            with pytest.raises(tx.ProjectTransactionError, match="clear"):
                pending.discard_changes()
        assert pending.output_dir.is_dir()


def test_uncached_metadata_survives_discard_and_commits_from_staging(project, monkeypatch):
    store, pid = project
    bundles = store._bundles
    original = bundles.read_current_revision(pid)
    store._projects.pop(pid)
    monkeypatch.setattr(store, "ensure_project_loaded", lambda *a, **kw: False)
    with tx.ProjectTransaction(store, pid, reason="restore", restore_unreadable=True) as pending:
        (pending.output_dir / "partial.csv").touch()
        pending.discard_changes()
        assert not (pending.output_dir / "partial.csv").exists()
        assert pending.commit()["revision"] == original + 1
    assert bundles.verify(bundles.bundle_path(pid))["project_id"] == pid
    with tx.ProjectTransaction(store, "missing", reason="restore", restore_unreadable=True) as missing:
        assert missing.output_dir.is_dir()
        with pytest.raises(tx.ProjectBundleError):
            missing.commit()
    assert not bundles.bundle_path("missing").exists()


def test_recovery_counts_only_actual_removals(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "nonstaging").mkdir()
    (staging / "p-work").mkdir()
    with monkeypatch.context() as m:
        m.setattr(tx.shutil, "rmtree", lambda *a, **kw: None)
        assert tx.recover_staging_directories(staging) == 0
    assert tx.recover_staging_directories(staging) == 1 and (staging / "nonstaging").exists()


def test_registry_lookup_heartbeat_and_interprocess_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(locks, "_registry", None)
    with pytest.raises(ValueError):
        locks.get_lock_registry()
    first = locks.get_lock_registry(tmp_path)
    assert first is locks.get_lock_registry()
    observer = locks.ProjectLockRegistry(tmp_path)
    updated = Event()
    utime = locks.os.utime

    def heartbeat(path, *a, **kw):
        utime(path, *a, **kw)
        if path == tmp_path / "trial.lock":
            updated.set()

    monkeypatch.setattr(locks, "_HEARTBEAT_INTERVAL", 0.01)
    monkeypatch.setattr(locks.os, "utime", heartbeat)
    with first.write_lock("trial", "analysis"):
        assert updated.wait(2)
        info = observer.get_lock_info("trial")
        assert info["locked"] and info["cross_process"] and info["operation"] == "analysis"
    assert not observer.get_lock_info("trial")["locked"]
    first._get_cross_process_lock("trial")._stop_heartbeat()


def test_windows_lease_offset_and_io_errors(tmp_path, monkeypatch):
    calls = []

    def claim(fd, mode, count):
        calls.append((locks.os.lseek(fd, 0, 1), mode, count))
        if len(calls) > 1:
            raise OSError(errno.EIO, "error")

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(LK_NBLCK=12, locking=claim))
    monkeypatch.setattr(locks, "sys", SimpleNamespace(platform="win32"))
    path = tmp_path / "file"
    path.write_bytes(b"existing")
    with locks.try_open_file_lock(path) as handle:
        assert calls == [(0, 12, 1)] and not handle.closed
    with pytest.raises(OSError) as caught:
        locks.try_open_file_lock(path)
    assert caught.value.errno == errno.EIO and path.read_bytes() == b"existing"
