"""Path-safety and durability regressions for the ZIP JSON history store."""

from __future__ import annotations

import pytest

from fnirs_flow.history.errors import HistoryObjectMissing
from fnirs_flow.history.models import HeadRef, HistoryState, RefsState
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore


def _state() -> HistoryState:
    return HistoryState(head=HeadRef(commit_id="a" * 64), refs=RefsState(heads={"main": "a" * 64}))


@pytest.mark.parametrize("object_id", ["../state", "../../outside", "a/../../b", "..", "", "/absolute"])
def test_object_ids_cannot_escape_history_directory(tmp_path, object_id):
    store = ZipJsonHistoryStore(tmp_path)

    with pytest.raises(ValueError):
        store.get_object(object_id)
    with pytest.raises(ValueError):
        store.has_object(object_id)


@pytest.mark.parametrize("commit_id", ["../state", "../../outside", "a/../../b", "..", "", "/absolute"])
def test_commit_ids_cannot_escape_history_directory(tmp_path, commit_id):
    store = ZipJsonHistoryStore(tmp_path)

    with pytest.raises(ValueError):
        store.get_commit(commit_id)
    with pytest.raises(ValueError):
        store.has_commit(commit_id)


def test_state_write_is_atomic_and_leaves_no_temporary_files(tmp_path):
    store = ZipJsonHistoryStore(tmp_path)
    store.initialize(_state())

    assert store.get_state().head.commit_id == "a" * 64
    history_dir = tmp_path / "history"
    assert list(history_dir.rglob("*.tmp")) == []


def test_valid_ids_are_still_readable(tmp_path):
    store = ZipJsonHistoryStore(tmp_path)
    missing = "0" * 64

    with pytest.raises(HistoryObjectMissing):
        store.get_object(missing)
