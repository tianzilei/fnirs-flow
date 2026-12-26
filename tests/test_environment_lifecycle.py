"""Test cache ownership, persisted readiness and cleanup inside temporary roots."""

import os
import time
from pathlib import Path

import pytest

from fnirs_flow.dependencies import environment_manager as env


@pytest.fixture
def cache(tmp_path):
    return env.EnvironmentManager(tmp_path / "cache")


def age(path):
    t = time.time() - 72 * 3600
    os.utime(path, (t, t))


def test_nonowner_cannot_unlock_and_timeout_is_not_success(cache, monkeypatch):
    lock = cache.get_lock("worker", "one")
    refused = cache.get_lock("worker", "one")
    assert lock.acquire(0.5)
    try:
        assert not refused.acquire(0.01)
        refused.release()
        assert not refused.acquire(0.01)
        monkeypatch.setattr(refused, "acquire", lambda: False)
        with pytest.raises(TimeoutError):
            with refused:
                pytest.fail("entered without a lease")
    finally:
        lock.release()
    with cache.get_lock("worker", "one"):
        assert not lock.acquire(0.01)


def test_nested_cache_reload_and_metadata_consistency(cache):
    cache.create_environment("a", "1")
    assert cache.publish_environment("a", "1")
    cache.create_environment("b", "2")
    assert cache.quarantine_environment("b", "2", "failed")
    root = cache.cache_root
    (root / "unrelated").touch()
    bad = root / "bad" / "3"
    bad.mkdir(parents=True)
    info = "environment_info.json"
    (bad / info).write_text("{")
    wrong = cache.create_environment("wrong", "x")
    (root / "a" / "2").mkdir()
    (root / "a" / "2" / info).write_text(wrong.model_dump_json())
    loaded = env.EnvironmentManager(root)
    assert loaded.environment_exists("a", "1")
    assert loaded.get_environment("b", "2").error == "failed"
    assert Path(loaded.get_environment("b", "2").path) == loaded.get_quarantine_path("b", "2")
    assert {x.environment_id for x in loaded.list_environments()} == {"a/1", "b/2"}
    (root / "a" / "1" / info).unlink()
    assert not loaded.environment_exists("a", "1")


def test_staging_cannot_reuse_other_bytes(cache):
    assert not cache.publish_environment("ghost", "1")
    assert not cache.quarantine_environment("ghost", "1")
    cache.create_environment("a", "one")
    with pytest.raises(FileExistsError):
        cache.create_environment("a", "one")
    assert cache.publish_environment("a", "one")
    with pytest.raises(FileExistsError):
        cache.create_environment("a", "one")
    unknown = cache.cache_root / "ghost" / ".staging-1"
    unknown.mkdir(parents=True)
    assert not cache.publish_environment("ghost", "1")
    assert cache.quarantine_environment("ghost", "1")
    assert cache.get_quarantine_path("ghost", "1").is_dir()


def test_only_stale_inactive_cache_entries_are_removed(cache):
    root = cache.cache_root
    (root / "file").touch()
    assert cache.cleanup_stale() == 0
    for revision in ["recent", "old", "locked", "ready", "failed", "new_failure"]:
        cache.create_environment("a", revision)
    cache.publish_environment("a", "ready")
    for revision in ["failed", "new_failure"]:
        cache.quarantine_environment("a", revision)
    (root / ".quarantine" / "note").touch()
    for path in (
        root / "a" / ".staging-old",
        root / "a" / ".staging-locked",
        root / "a" / "ready",
        root / ".quarantine" / "a" / "failed",
    ):
        age(path)
    with cache.get_lock("a", "locked"):
        assert cache.cleanup_stale() == 2
        assert (root / "a" / ".staging-locked").is_dir()
    assert cache.cleanup_stale() == 1
    assert cache.environment_exists("a", "ready")
    assert cache.get_environment("a", "failed") is None
    assert cache.get_environment("a", "old") is None
    assert cache.remove_environment("a", "new_failure")
    assert cache.remove_environment("a", "recent")
    assert not cache.remove_environment("unknown", "gone")


def test_cache_cleanup_ignores_symlinked_profile(cache, tmp_path):
    other = tmp_path / "outside"
    target = other / ".staging-temp"
    target.mkdir(parents=True)
    age(target)
    (cache.cache_root / "linked").symlink_to(other, target_is_directory=True)
    assert cache.cleanup_stale() == 0 and target.exists()
    with pytest.raises(ValueError, match="cache root"):
        cache.remove_environment("linked", "temp")
    with pytest.raises(ValueError, match="cache root"):
        cache.create_environment("linked", "other")
    assert not (other / ".staging-other").exists()


@pytest.mark.parametrize("already_removed", [True, False])
def test_removal_errors_do_not_drop_live_metadata(cache, monkeypatch, already_removed):
    cache.create_environment("a", "one")
    cache.publish_environment("a", "one")
    original = env.shutil.rmtree

    def fail(path):
        if already_removed:
            original(path)
        raise OSError("injected removal error")

    monkeypatch.setattr(env.shutil, "rmtree", fail)
    assert cache.remove_environment("a", "one") is already_removed
    assert cache.environment_exists("a", "one") != already_removed


def test_stale_or_unowned_cache_entries(cache):
    lock = cache.get_lock("a", "b")
    with lock:
        assert not lock.acquire(0)
    for invalid in [-1.0, float("nan")]:
        with pytest.raises(ValueError, match="age"):
            cache.cleanup_stale(invalid)
    root = cache.cache_root
    old = root / "a" / ".staging-unknown"
    old.mkdir(parents=True)
    age(old)
    (root / "a" / ".staging-file").touch()
    assert cache.cleanup_stale() == 1
    cache.create_environment("a", "2")
    assert cache.publish_environment("a", "2")
    assert not cache.publish_environment("a", "2")
