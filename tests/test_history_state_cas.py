"""Concurrent-save protection for history state."""

from __future__ import annotations

import pytest

from fnirs_flow.history.errors import BranchHeadConflict
from fnirs_flow.history.memory_store import MemoryHistoryStore
from fnirs_flow.history.models import HeadRef, HistoryState, RefsState
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore


def _state() -> HistoryState:
    return HistoryState(head=HeadRef(commit_id="a" * 64), refs=RefsState(heads={"main": "a" * 64}))


@pytest.mark.parametrize("factory", [lambda tmp: MemoryHistoryStore(), ZipJsonHistoryStore])
def test_stale_state_save_is_rejected(tmp_path, factory):
    store = factory(tmp_path)
    store.initialize(_state())
    first = store.get_state()
    second = store.get_state()

    first.refs.heads["main"] = "b" * 64
    store.save_state(first)
    second.refs.heads["main"] = "c" * 64

    with pytest.raises(BranchHeadConflict):
        store.save_state(second)
    assert store.get_state().refs.heads["main"] == "b" * 64
