"""Atomic persistence for machine-local URI bindings and data roots."""

from __future__ import annotations

import json

import pytest

from fnirs_flow.infrastructure import filesystem
from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore
from fnirs_flow.infrastructure.uri import URIBindingStore


def test_uri_bindings_survive_a_corrupt_file_and_write_atomically(tmp_path, caplog):
    path = tmp_path / "uri_bindings.json"
    path.write_text("{broken", encoding="utf-8")
    store = URIBindingStore(tmp_path)
    assert store.list_bindings() == {}
    assert "corrupt URI bindings" in caplog.text

    target = tmp_path / "dataset"
    target.mkdir()
    store.bind("study", target)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["bindings"]["study"] == str(target.resolve())
    assert not list(tmp_path.glob(".uri_bindings.json.*.tmp"))


def test_uri_binding_write_failure_preserves_previous_file(tmp_path, monkeypatch):
    target = tmp_path / "dataset"
    target.mkdir()
    store = URIBindingStore(tmp_path)
    store.bind("study", target)

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(filesystem.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated"):
        store.bind("other", target)

    payload = json.loads((tmp_path / "uri_bindings.json").read_text(encoding="utf-8"))
    assert payload["bindings"] == {"study": str(target.resolve())}


def test_data_roots_store_is_atomic_and_reports_corruption(tmp_path, caplog):
    path = tmp_path / "project_data_roots.json"
    path.write_text("[]", encoding="utf-8")
    store = ProjectDataRootStore(tmp_path)
    assert store.get("missing") == ""
    assert "non-object 'roots'" in caplog.text or "corrupt project data roots" in caplog.text

    store.set("p1", str(tmp_path / "data"))
    assert json.loads(path.read_text(encoding="utf-8"))["roots"]["p1"] == str(tmp_path / "data")
