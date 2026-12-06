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
