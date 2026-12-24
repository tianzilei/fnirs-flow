"""Portable CSV/TSV export, including legacy provenance fields."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from fnirs_flow.exporters.package_exporter import (
    expected_single_run_content,
    export_package,
    portable_tabular_bytes,
    read_single_run_content,
)
from fnirs_flow.infrastructure.portability import (
    feature_freeze_identity_sha256,
    find_absolute_path_records,
    find_archive_absolute_path_records,
    is_absolute_local_path,
)
from fnirs_flow.processed_hb.derivatives import freeze_processed_hb_feature_artifacts
from tests.package_inputs import write_package_inputs


def _write_table(path: Path, rows: list[list[str]], delimiter: str = ",", newline: str = "\r\n") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, delimiter=delimiter, lineterminator=newline)
        writer.writerows(rows)
    return path.read_bytes()


def _read_table(content: bytes, delimiter: str = ",") -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8"), newline=""), delimiter=delimiter))


def test_large_tabular_path_scan_streams_and_preserves_logical_row_numbers(tmp_path, monkeypatch):
    table = tmp_path / "paths.tsv"
    with table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(["id", "note"])
        for index in range(10_000):
            writer.writerow([index, "two lines\n" + "data" * 60])
        writer.writerow([10_000, "path follows\n/home/researcher/window.json"])
    package = tmp_path / "paths.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.write(table, table.name)

    def prohibit_eager_read(*args, **kwargs):
        pytest.fail("Table scan used a whole-file read")

    monkeypatch.setattr(Path, "read_text", prohibit_eager_read)
    monkeypatch.setattr(zipfile.ZipFile, "read", prohibit_eager_read)
    expected = "row 10002, column 2 (note)"
    assert find_absolute_path_records(table) == [expected]
    with zipfile.ZipFile(package) as archive:
        assert find_archive_absolute_path_records(archive) == [f"paths.tsv: {expected}"]


@pytest.mark.parametrize(("suffix", "delimiter", "newline"), [(".csv", ",", "\r\n"), (".tsv", "\t", "\n")])
def test_export_rewrites_all_tabular_local_paths(tmp_path, suffix, delimiter, newline):
    root = tmp_path / "flow"
    write_package_inputs(root)
    source = root / "derivatives" / f"channel_annotation_table{suffix}"
    project_path = str(root / "frozen_inputs" / "windows.csv")
    paths = [
        "/Volumes/external drive/mapping.csv",
        "/Users/researcher/annotations.tsv",
        r"C:\Users\researcher\windows.csv",
        "file:///Users/researcher/masks.csv",
        project_path,
        "project://outputs/already.csv",
        "external-data://dataset/already.tsv",
        "",
    ]
    note = '\u4e2d\u6587, tab\tand "quotes"\nsecond line\r\nthird line'
    original = _write_table(source, [["mapping_source", "note"], *[[path, note] for path in paths]], delimiter, newline)
    snapshot = {"snapshot_id": "snap-1", "flow": {"name": "Portable fixture"}}
    attempt = {"attempt_id": "attempt-1", "artifact_path": project_path}
    package = export_package(root, tmp_path / "portable.fnirsflow.zip", selected_snapshot=snapshot,
                             selected_attempt=attempt)
    assert expected_single_run_content(root, snapshot, attempt) == read_single_run_content(package)

    with zipfile.ZipFile(package) as archive:
        rows = _read_table(archive.read(f"derivatives/{source.name}"), delimiter)
        rewritten = [row["mapping_source"] for row in rows]
        assert rewritten[:5] == [
            "external-data://local/mapping.csv",
            "external-data://local/annotations.tsv",
            "external-data://local/windows.csv",
            "external-data://local/masks.csv",
            "project://outputs/frozen_inputs/windows.csv",
        ]
        assert rewritten[5:] == paths[5:]
        assert all(row["note"] == note for row in rows)
        assert archive.read(f"derivatives/{source.name}").startswith(f"mapping_source{delimiter}note{newline}".encode())
        audit = _read_table(archive.read("portable_path_rewrites.csv"))
        assert len(audit) == 5
        assert list(audit[0]) == ["member", "column", "original_sha256", "original_basename", "replacement"]
        assert {row["original_sha256"] for row in audit} == {
            hashlib.sha256(path.encode()).hexdigest() for path in paths[:5]
        }
        assert {row["column"] for row in audit} == {"mapping_source"}
        assert {row["member"] for row in audit} == {f"derivatives/{source.name}"}
        assert all(not is_absolute_local_path(value) for row in audit for value in row.values())
        assert not find_archive_absolute_path_records(archive)
    assert source.read_bytes() == original


def test_export_omits_machine_local_command_from_a_legacy_feature_freeze(tmp_path):
    root = tmp_path / "flow"
    write_package_inputs(root)
    derivatives = root / "derivatives" / "features"
    derivatives.mkdir(parents=True)
    frozen_input = tmp_path / "fixture.json"
    frozen_input.write_text("{}", encoding="utf-8")
    import gzip

    for artifact in ("channel_window_features.csv.gz", "channel_window_qc.csv.gz"):
        (derivatives / artifact).write_bytes(gzip.compress(b"channel_id\nch001\n"))
    source = freeze_processed_hb_feature_artifacts(
        derivatives,
        config_path=frozen_input,
        input_manifest_path=frozen_input,
        mapping_path=frozen_input,
        software_version="fixture",
        git_commit="fixture",
        command="fnirs-flow run --outdir=/home/researcher/work",
    )
    original = source.read_bytes()
    package = export_package(root, tmp_path / "portable.fnirsflow.zip")
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read(f"derivatives/features/{source.name}"))
        assert not find_archive_absolute_path_records(archive)
    assert manifest["command"] == "<machine-local command omitted>"
    assert manifest["freeze_identity_sha256"] == feature_freeze_identity_sha256(manifest)
    assert manifest["freeze_identity_sha256"] != json.loads(original)["freeze_identity_sha256"]
    assert source.read_bytes() == original


def test_export_rewrites_frozen_population_paths(tmp_path):
    root = tmp_path / "flow"
    write_package_inputs(root)
    source = root / "frozen_inputs" / "analysis_population_manifest.csv"
    _write_table(source, [
        ["artifact_mask_uri", "window_set_uri"],
        ["/Volumes/data/mask.csv", str(root / "frozen_inputs" / "windows.csv")],
    ])
    package = export_package(root, tmp_path / "frozen.fnirsflow.zip")
    with zipfile.ZipFile(package) as archive:
        row = _read_table(archive.read("frozen_inputs/analysis_population_manifest.csv"))[0]
        assert row == {
            "artifact_mask_uri": "external-data://local/mask.csv",
            "window_set_uri": "project://outputs/frozen_inputs/windows.csv",
        }


def test_project_root_and_file_uri_have_distinct_portable_targets(tmp_path):
    root = tmp_path / "flow"
    write_package_inputs(root)
    source = root / "derivatives" / "roots.csv"
    _write_table(source, [["path"], [str(root)], [(root / "mask.csv").as_uri()]])
    content, rewrites = portable_tabular_bytes(source, root)
    assert [row["path"] for row in _read_table(content)] == [
        "project://outputs", "external-data://local/mask.csv",
    ]
    assert len(rewrites) == 2


@pytest.mark.parametrize(("name", "uri_column"), [
    ("input_provenance.csv", "input_uri"),
    ("run_manifest.csv", "fnirs_signal_uri"),
    ("input_manifest.csv", "other_uri"),
])
def test_legacy_provenance_rules_precede_general_rewrites(tmp_path, name, uri_column):
    root = tmp_path / "flow"
    write_package_inputs(root)
    # input_manifest.csv can also occur in a derivative subdirectory.
    source = root / "derivatives" / name
    _write_table(source, [
        ["local_path", uri_column, "other_path"],
        ["/Users/researcher/private.csv", r"C:\data\signal.csv", "/Volumes/data/mask.tsv"],
        ["", "external-data://existing/signal.csv", "project://outputs/already.csv"],
    ])
    package = export_package(root, tmp_path / "legacy.fnirsflow.zip")
    with zipfile.ZipFile(package) as archive:
        rows = _read_table(archive.read(f"derivatives/{name}"))
        namespace = "local" if name == "input_manifest.csv" else "vendor-processed-hb"
        assert rows[0] == {
            "local_path": "",
            uri_column: f"external-data://{namespace}/signal.csv",
            "other_path": "external-data://local/mask.tsv",
        }
        assert rows[1][uri_column] == "external-data://existing/signal.csv"
        audit = _read_table(archive.read("portable_path_rewrites.csv"))
        assert len(audit) == 3  # Each original cell is recorded once, after its final rewrite.
        assert next(row for row in audit if row["column"] == "local_path")["replacement"] == ""
        assert not find_archive_absolute_path_records(archive)


def test_no_rewrite_audit_for_already_portable_tables(tmp_path):
    root = tmp_path / "flow"
    write_package_inputs(root)
    source = root / "derivatives" / "portable.csv"
    _write_table(source, [["uri"], ["project://outputs/result.csv"], [""]])
    content, rewrites = portable_tabular_bytes(source, root)
    assert not rewrites
    assert _read_table(content)[0]["uri"] == "project://outputs/result.csv"
    package = export_package(root, tmp_path / "portable.fnirsflow.zip")
    with zipfile.ZipFile(package) as archive:
        assert "portable_path_rewrites.csv" not in archive.namelist()


def test_unrewritten_embedded_path_reports_member_and_column(tmp_path):
    root = tmp_path / "flow"
    write_package_inputs(root)
    _write_table(root / "derivatives" / "notes.tsv", [["note"], ["Read from /Users/researcher/data.csv"]], "\t")
    with pytest.raises(ValueError, match=r"derivatives/notes.tsv: row 2, column 1 \(note\)"):
        export_package(root, tmp_path / "invalid.fnirsflow.zip")


def test_appledouble_sidecar_is_skipped(tmp_path):
    """AppleDouble ``._`` files on exFAT/SMB volumes are binary metadata, not content."""
    root = tmp_path / "flow"
    write_package_inputs(root / "compiled")
    (root / "compiled" / "plan.json").write_text('{"flow_id": "f"}', encoding="utf-8")
    derivatives = root / "derivatives" / "processed_hb_first_level"
    derivatives.mkdir(parents=True)
    (derivatives / "channel_map.csv").write_text("channel\nch001\n", encoding="utf-8")
    sidecar = derivatives / "._channel_map.csv"
    sidecar.write_bytes(b"\x00\xb0" + bytes(range(64)))

    package = root / "out.fnirsflow.zip"
    export_package(root, package, profile_id="reproducibility_package")

    with zipfile.ZipFile(package) as zf:
        names = zf.namelist()
    assert "derivatives/processed_hb_first_level/channel_map.csv" in names
    assert not any(Path(name).name.startswith("._") for name in names)
