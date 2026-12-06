"""NIRS-SPM projection output ownership regressions."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fnirs_flow.adapters.nirsspm_projection import _projection_stem_for_source


def _manifest(path: Path, source: Path, *, size: int, mtime: int) -> None:
    path.write_text(
        json.dumps(
            {
                "source_file": str(source),
                "source_file_size": size,
                "source_file_modified": mtime,
            }
        ),
        encoding="utf-8",
    )


def test_same_source_reuses_projection_stem(tmp_path):
    source = tmp_path / "coords.csv"
    source.write_text("x,y,z\n1,2,3\n", encoding="utf-8")
    stat = source.stat()
    manifest = tmp_path / "set_nirsspm_surface_projection_manifest.json"
    _manifest(manifest, source, size=stat.st_size, mtime=stat.st_mtime_ns)

    assert _projection_stem_for_source(tmp_path, "set", source) == "set"


def test_different_source_disambiguates_projection_stem(tmp_path):
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    first.write_text("x,y,z\n1,2,3\n", encoding="utf-8")
    second.write_text("x,y,z\n4,5,6\n", encoding="utf-8")
    stat = first.stat()
    manifest = tmp_path / "set_nirsspm_surface_projection_manifest.json"
    _manifest(manifest, first, size=stat.st_size, mtime=stat.st_mtime_ns)

    stem = _projection_stem_for_source(tmp_path, "set", second)

    assert stem.startswith("set_second_")


def test_conflicting_disambiguated_output_fails_closed(tmp_path):
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    first.write_text("x,y,z\n1,2,3\n", encoding="utf-8")
    second.write_text("x,y,z\n4,5,6\n", encoding="utf-8")
    stat = first.stat()
    _manifest(
        tmp_path / "set_nirsspm_surface_projection_manifest.json",
        first,
        size=stat.st_size,
        mtime=stat.st_mtime_ns,
    )
    stem = _projection_stem_for_source(tmp_path, "set", second)
    (tmp_path / f"{stem}_nirsspm_surface_projection_manifest.json").write_text("{}", encoding="utf-8")

    with pytest.raises(FileExistsError, match="NIRSSPM_OUTPUT_CONFLICT"):
        _projection_stem_for_source(tmp_path, "set", second)
