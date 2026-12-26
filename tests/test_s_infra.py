"""Durability and cache isolation when a file changes underneath a run."""

import importlib.metadata as metadata
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from fnirs_flow.infrastructure import (
    concurrency as locks,
)
from fnirs_flow.infrastructure import (
    filesystem,
)
from fnirs_flow.infrastructure import (
    preprocessing_cache as pc,
)
from fnirs_flow.infrastructure import (
    run_archive_store as runs,
)
from fnirs_flow.infrastructure.portability import find_absolute_path_records
from fnirs_flow.infrastructure.uri import URIBindingStore
from tests.test_bundle_recovery_guards import workspace


def test_failed_lock_creation_releases_descriptor_and_heartbeat(tmp_path, monkeypatch):
    assert locks.ProjectLock("example").read_count == 0
    path = tmp_path / "project.lock"
    lock = locks.CrossProcessLock(path)
    original = Path.open

    def fail_write(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if self == path and args == ("x",):
            result.write = Mock(side_effect=OSError("disk full"))
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_write)
        with pytest.raises(OSError, match="disk full"):
            lock.acquire("edit", timeout=0.5)
    assert not path.exists()
    with monkeypatch.context() as patch:
        patch.setattr(locks, "_HEARTBEAT_INTERVAL", 0.001)
        patch.setattr(locks.os, "utime", Mock(side_effect=OSError("gone")))
        lock.acquire("save", timeout=0.5)
        lock._heartbeat_thread.join(timeout=2)
        assert not lock._heartbeat_thread.is_alive()
        patch.setattr(Path, "unlink", Mock(side_effect=OSError("busy")))
        lock.release()
    next_owner = locks.CrossProcessLock(path)
    next_owner.acquire("restore", timeout=0.5)
    try:
        assert next_owner.read_holder()["operation"] == "restore"
    finally:
        next_owner.release()


def test_concurrent_metadata_cleanup_does_not_touch_data(tmp_path, monkeypatch):
    hidden = tmp_path / "._small"
    hidden.touch()
    raw = tmp_path / "small"
    raw.write_bytes(b"raw")
    remove = Path.unlink

    def race(path):
        remove(path)
        remove(path)

    monkeypatch.setattr(Path, "unlink", race)
    assert not filesystem.remove_macos_metadata_entries(tmp_path)
    assert raw.read_bytes() == b"raw" and not hidden.exists()


@pytest.mark.parametrize("suffix", [".csv", ".json"])
def test_unreadable_portable_file_is_not_a_clean_report(tmp_path, suffix):
    path = tmp_path / ("data" + suffix)
    assert find_absolute_path_records(path) == ["<not-valid-utf8>"]
    assert find_absolute_path_records(path, content=b"\xff") == ["<not-valid-utf8>"]
    assert find_absolute_path_records(path.with_suffix(".jsonl"), content=b"{}\n{") == ["line 2:<invalid-json>"]


def test_bind_failure_restores_current_dataset(tmp_path, monkeypatch):
    store = URIBindingStore(tmp_path)
    store.bind("raw", tmp_path)
    monkeypatch.setattr(store, "_save", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError, match="full"):
        store.bind("raw", tmp_path / "gone")
    assert store.get_binding("raw") == URIBindingStore(tmp_path).get_binding("raw") == tmp_path.resolve()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="Private cache needs no-follow reads")
def test_cache_races_fall_back_to_fresh_computation(tmp_path, monkeypatch):
    original_link = os.link

    def compete(source, destination):
        original_link(source, destination)
        original_link(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(pc, "Path", lambda path: tmp_path if path == "/tmp" else Path(path))
        patch.setattr(os, "link", compete)
        key = pc._secret()
        assert len(key) == 32 and key == pc._secret()
    monkeypatch.setattr(pc, "_secret", lambda: key)
    with monkeypatch.context() as patch:
        patch.setattr(metadata, "version", Mock(side_effect=metadata.PackageNotFoundError()))
        assert pc._runtime_identity.__wrapped__()["packages"] == {}
    raw = tmp_path / "source.snirf"
    raw.write_bytes(b"signal")
    src = pc.SourceFingerprint.read(str(raw))
    step = pc.CacheStep(tmp_path / "cache", src, "filter", {})
    assert step.compute({}, lambda: 3) == 3
    path = next(step.root.glob("*.pkl"))
    path.chmod(0o644)
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", Mock(side_effect=OSError("full")))
        assert step.compute({}, lambda: 7) == 7 and step.status == "miss"
    assert step.compute({}, lambda: 8) == 8 and step.compute({}, lambda: 9) == 8
    raw.unlink()
    assert step.compute({}, lambda: 10) == 10 and step.provenance() == {"status": "bypass"}


def test_run_receipt_identifies_published_bytes_despite_directory_sync_error(tmp_path, monkeypatch):
    layout = workspace(tmp_path / "workspace")
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("not supported")))
    digest, path = runs.publish_run_archive(tmp_path / "archive", "demo", layout)
    assert digest == filesystem.sha256_file(path)
    assert runs.archive_path(tmp_path / "archive", digest) == path
