"""Path-safety regressions for processed-Hb frozen artifact resolution."""

from __future__ import annotations

import pytest

from fnirs_flow.execution.processed_hb_pipeline import _resolve, _resolve_manifest_artifact


def test_manifest_artifact_cannot_escape_the_compiled_directory(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        _resolve_manifest_artifact("../secret.txt", compiled, None)


def test_external_data_uri_cannot_escape_the_bound_root(tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    (tmp_path / "secret.txt").write_text("x", encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        _resolve("external-data://dataset/../secret.txt", data_root)


def test_basename_fallback_only_applies_to_the_bound_data_root(tmp_path):
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "fnirs_events.tsv").write_text("wrong", encoding="utf-8")
    data_root = tmp_path / "data"
    data_root.mkdir()
    (data_root / "fnirs_events.tsv").write_text("right", encoding="utf-8")

    resolved = _resolve_manifest_artifact("frozen_inputs/fnirs_events.tsv", compiled, data_root)

    assert resolved == data_root / "fnirs_events.tsv"
