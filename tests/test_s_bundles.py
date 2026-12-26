"""Detect silent omissions and preserve the last complete revision on failed saves."""

import os
import zipfile
from pathlib import Path
from unittest.mock import Mock

import pytest

from fnirs_flow.infrastructure import project_bundle as b
from tests.test_bundle_recovery_guards import workspace


@pytest.fixture
def manager(tmp_path):
    return b.ProjectBundleManager(tmp_path / "projects", retained_versions=2)


def populate(manager):
    root = workspace(manager.workspace_path("demo"))
    output = root / "outputs" / "trace.json"
    output.parent.mkdir()
    output.write_text('{"beta":12}')
    manifest = manager.save("demo", reason="initial")
    assert "outputs/trace.json" in manifest["files"]
    return output, manager.bundle_path("demo")


@pytest.mark.parametrize("follow", [True, False])
def test_unreadable_result_cannot_disappear_from_the_next_revision(manager, monkeypatch, follow):
    result, bundle = populate(manager)
    before = bundle.read_bytes()
    original = Path.stat

    def broken(self, *args, **kwargs):
        if self == result and kwargs.get("follow_symlinks", True) is follow:
            raise PermissionError("no access")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", broken)
    with pytest.raises(b.ProjectBundleError, match="trace.json"):
        manager.save("demo", reason="edit")
    assert bundle.read_bytes() == before


def test_direct_save_requires_an_explicit_recovery_for_damaged_results(manager, tmp_path):
    _, bundle = populate(manager)
    manager.save("demo", reason="second")
    bundle.write_bytes(b"corrupt")
    with pytest.raises(b.ProjectBundleError, match="Unreadable"):
        manager.read_committed_json("demo", "project.json")
    with pytest.raises(b.ProjectBundleError, match="Execution jobs"):
        manager.read_committed_execution_jobs("demo")
    with pytest.raises(b.ProjectBundleError):
        manager.save("demo", reason="edit")
    assert bundle.read_bytes() == b"corrupt"
    versions = manager.version_root / "demo"
    (versions / ("revision-unknown" + b.BUNDLE_SUFFIX)).write_bytes(b"bad")
    restored = manager.restore("demo", 1)
    assert restored["revision"] > 1
    assert any(p.read_bytes() == b"corrupt" for p in versions.glob("corrupt-*"))
    assert all(row["revision"] > 0 for row in manager.list_versions("demo"))


@pytest.mark.parametrize("error", [OSError("busy"), b.ProjectLockTimeoutError("demo", 0)])
def test_migration_of_locked_or_invalid_directories_leaves_originals(manager, monkeypatch, error):
    old = workspace(manager.base_dir / "demo")
    invalid = workspace(manager.base_dir / "bad id!")
    locks = b.get_lock_registry(manager.base_dir / ".locks")
    monkeypatch.setattr(locks, "acquire_write", Mock(side_effect=error))
    manager.migrate_legacy_directories()
    assert all((x / "project.json").is_file() for x in (old, invalid))
    assert not manager.bundle_path("demo").exists()


@pytest.mark.parametrize("failure", ["reopen", "read"])
def test_unavailable_previous_member_is_rebuilt_from_workspace(manager, monkeypatch, failure):
    result, bundle = populate(manager)
    original_verify = manager.verify
    open_zip = zipfile.ZipFile

    def verify(path, **kw):
        manifest = original_verify(path, **kw)
        if path == bundle:

            def attempt(*args, **kwargs):
                monkeypatch.setattr(zipfile, "ZipFile", open_zip)
                if failure == "reopen":
                    raise OSError("busy")
                stream = open_zip(*args, **kwargs)
                stream.read = Mock(side_effect=KeyError("moved"))
                return stream

            monkeypatch.setattr(zipfile, "ZipFile", attempt)
        return manifest

    monkeypatch.setattr(manager, "verify", verify)
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("unsupported")))
    updated = manager.save("demo", reason="edit")
    assert updated["revision"] == 2
    with open_zip(bundle) as archive:
        assert archive.read("outputs/trace.json") == result.read_bytes()


def test_housekeeping_failure_does_not_revert_a_verified_commit(manager, monkeypatch, tmp_path, caplog):
    _, bundle = populate(manager)
    manager.retained_versions = 0
    unlink = Path.unlink

    def fail_label(path, *args, **kwargs):
        if path.name.endswith(".label.json"):
            raise OSError("label locked")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_label)
    manager.save("demo", reason="next")
    assert "Failed to remove the label" in caplog.text
    monkeypatch.setattr(manager, "_prune_versions", Mock(side_effect=OSError("busy")))
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("unsupported")))
    manager.save_from_staging("demo", workspace(tmp_path / "stage"), reason="third")
    assert manager.verify(bundle, expected_project_id="demo")["revision"] == 3
    assert "pruning failed" in caplog.text


def test_directory_scan_error_does_not_commit_partial_output(manager, monkeypatch):
    result, bundle = populate(manager)
    previous = bundle.read_bytes()
    original = Path.iterdir

    def fail(path):
        if path == result.parent:
            raise OSError("directory unavailable")
        return original(path)

    monkeypatch.setattr(Path, "iterdir", fail)
    with pytest.raises(b.ProjectBundleError, match="Cannot list"):
        manager.save("demo", reason="edit")
    assert bundle.read_bytes() == previous


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_named_pipe_cannot_supply_a_saved_measurement(manager):
    result, bundle = populate(manager)
    previous = bundle.read_bytes()
    os.mkfifo(result.parent / "live.json")
    with pytest.raises(b.ProjectBundleError, match="Unsupported project file type"):
        manager.save("demo", reason="edit")
    assert bundle.read_bytes() == previous
