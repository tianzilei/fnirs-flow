"""Dirty-state and commit-eligibility consistency regressions."""

from __future__ import annotations

from fnirs_flow.history.memory_store import MemoryHistoryStore
from fnirs_flow.history.service import HistoryService


def _service(flow):
    service = HistoryService(MemoryHistoryStore())
    service.initialize(flow)
    return service, flow


def test_metadata_only_change_marks_the_history_dirty():
    flow = {"flow_atoms": [], "edges": [], "metadata": {"name": "before"}}
    service, _ = _service(flow)

    changed = {"flow_atoms": [], "edges": [], "metadata": {"name": "after"}}

    assert service.check_dirty(changed) is True
    assert service.check_dirty(flow) is False


def test_dirty_state_matches_commit_eligibility():
    flow = {"flow_atoms": [], "edges": [], "metadata": {"name": "before"}}
    service, original = _service(flow)
    changed = {"flow_atoms": [], "edges": [], "metadata": {"name": "after"}}
    service.commit(changed, "metadata edit")

    assert service.check_dirty(changed) is False
