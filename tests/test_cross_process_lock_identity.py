"""Ownership regressions for the cross-process project lock."""

from __future__ import annotations

import os

from fnirs_flow.infrastructure.concurrency import CrossProcessLock


def test_release_does_not_delete_a_successors_lock(tmp_path):
    path = tmp_path / "project.lock"
    first = CrossProcessLock(path)
    first.acquire(operation="first")

    # Simulate the first holder losing its lock file (heartbeat lapse/crash).
    os.unlink(path)
    second = CrossProcessLock(path)
    holder = second.acquire(operation="second")

    first.release()

    assert path.exists()
    assert second.read_holder()["holder_id"] == holder.holder_id
    second.release()
    assert not path.exists()


def test_normal_release_removes_its_own_lock(tmp_path):
    path = tmp_path / "project.lock"
    lock = CrossProcessLock(path)
    lock.acquire(operation="only")

    lock.release()

    assert not path.exists()


def test_stale_lock_is_taken_over(tmp_path):
    import json
    import time

    path = tmp_path / "project.lock"
    path.write_text(json.dumps({"holder_id": "crashed"}), encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))

    lock = CrossProcessLock(path)
    holder = lock.acquire(operation="fresh", timeout=2)

    assert lock.read_holder()["holder_id"] == holder.holder_id
    lock.release()


def test_fresh_lock_is_not_taken_over(tmp_path):
    import json

    path = tmp_path / "project.lock"
    path.write_text(json.dumps({"holder_id": "alive"}), encoding="utf-8")

    lock = CrossProcessLock(path)

    assert lock._take_over_stale() is False
    assert lock.read_holder()["holder_id"] == "alive"


def test_release_preserves_an_unreadable_lock(tmp_path):
    path = tmp_path / "project.lock"
    lock = CrossProcessLock(path)
    lock.acquire(operation="only")

    # A successor can create the file before its holder JSON is fully written.
    # Losing the ability to prove ownership must not delete the file.
    path.write_text("", encoding="utf-8")
    lock.release()

    assert path.exists()
