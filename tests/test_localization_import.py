"""Tests for executable localization projection CSV import."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from fnirs_flow.adapters.localization_import import import_projection_coordinate_csv


def test_import_projection_coordinate_csv_standardizes_protocol02_shape(tmp_path):
    source = tmp_path / "protocol02.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "group_id",
                "point_index",
                "optode_name",
                "actual_projected_mni_x",
                "actual_projected_mni_y",
                "actual_projected_mni_z",
                "adjusted_projected_mni_x",
                "adjusted_projected_mni_y",
                "adjusted_projected_mni_z",
                "match_status",
                "accuracy_caveat",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "group_id": "Protocol02_QYZ",
                "point_index": "1",
                "optode_name": "LR1",
                "actual_projected_mni_x": "1",
                "actual_projected_mni_y": "2",
                "actual_projected_mni_z": "3",
                "adjusted_projected_mni_x": "4",
                "adjusted_projected_mni_y": "5",
                "adjusted_projected_mni_z": "6",
                "match_status": "complete_ready_to_use",
                "accuracy_caveat": "not_claimed_to_reproduce_nirsspm_accuracy",
            }
        )

    result = import_projection_coordinate_csv(source, tmp_path / "out", atom_id="loc")

    handles = result["output_handles"]
    assert handles["type"] == "ProjectedMNIChannels"
    assert handles["rows"] == 1
    assert handles["optodes"] == 1
    assert handles["not_nirsspm_equivalent"] is True
    assert json.loads((tmp_path / "out" / "Protocol02_QYZ_projected_mni_channels.json").read_text(encoding="utf-8"))[
        "coordinate_columns"
    ] == ["adjusted_projected_mni_x", "adjusted_projected_mni_y", "adjusted_projected_mni_z"]


def test_import_projection_coordinate_csv_filters_unmatched_and_fiducials(tmp_path):
    source = tmp_path / "combined.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "group_id",
                "raw_index",
                "projection_label",
                "projection_kind",
                "projected_mni_x",
                "projected_mni_y",
                "projected_mni_z",
                "match_status",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "group_id": "G3",
                "raw_index": "1",
                "projection_label": "NzHS",
                "projection_kind": "fiducial_or_reference",
                "projected_mni_x": "",
                "projected_mni_y": "",
                "projected_mni_z": "",
                "match_status": "matched",
            }
        )
        writer.writerow(
            {
                "group_id": "G3",
                "raw_index": "2",
                "projection_label": "CH01",
                "projection_kind": "channel",
                "projected_mni_x": "10",
                "projected_mni_y": "20",
                "projected_mni_z": "30",
                "match_status": "matched",
            }
        )
        writer.writerow(
            {
                "group_id": "G3",
                "raw_index": "3",
                "projection_label": "CH02",
                "projection_kind": "channel",
                "projected_mni_x": "11",
                "projected_mni_y": "21",
                "projected_mni_z": "31",
                "match_status": "review",
            }
        )

    result = import_projection_coordinate_csv(source, tmp_path / "out")

    handles = result["output_handles"]
    assert handles["rows"] == 1
    assert handles["channels"] == 1
    assert result["output"]["skipped_missing_mni"] == 1
    assert result["output"]["skipped_status"] == 1


def _write_projection_csv(path, group_id: str, label: str, x: float) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "group_id",
                "projection_label",
                "projection_kind",
                "projected_mni_x",
                "projected_mni_y",
                "projected_mni_z",
                "match_status",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "group_id": group_id,
                "projection_label": label,
                "projection_kind": "channel",
                "projected_mni_x": str(x),
                "projected_mni_y": "2",
                "projected_mni_z": "3",
                "match_status": "matched",
            }
        )


def test_same_coordinate_set_does_not_overwrite_other_sources(tmp_path):
    first = tmp_path / "sub-01.csv"
    second = tmp_path / "sub-02.csv"
    _write_projection_csv(first, "GROUP_A", "CH01", 1)
    _write_projection_csv(second, "GROUP_A", "CH02", 9)

    first_result = import_projection_coordinate_csv(first, tmp_path / "out", coordinate_set_id="GROUP_A")
    first_json = Path(first_result["artifact_paths"][1])
    first_json_before = first_json.read_text(encoding="utf-8")
    assert first_json == tmp_path / "out" / "GROUP_A_projected_mni_channels.json"

    second_result = import_projection_coordinate_csv(second, tmp_path / "out", coordinate_set_id="GROUP_A")

    first_paths = {str(path) for path in first_result["artifact_paths"]}
    second_paths = {str(path) for path in second_result["artifact_paths"]}
    assert first_paths.isdisjoint(second_paths)
    # The first subject's artifacts must be untouched by the second import.
    assert json.loads(first_json.read_text(encoding="utf-8"))["source_file"].endswith("sub-01.csv")
    assert json.loads(first_json.read_text(encoding="utf-8")) == json.loads(first_json_before)
    assert json.loads(Path(second_result["artifact_paths"][1]).read_text(encoding="utf-8"))["source_file"].endswith(
        "sub-02.csv"
    )


def test_conflicting_imports_raise_instead_of_overwriting(tmp_path):
    source = tmp_path / "projection.csv"
    _write_projection_csv(source, "G1", "CH01", 1)

    import_projection_coordinate_csv(source, tmp_path / "out", coordinate_set_id="G1")
    import_projection_coordinate_csv(source, tmp_path / "out", coordinate_set_id="G1")

    with pytest.raises(FileExistsError, match="LOCALIZATION_OUTPUT_CONFLICT"):
        import_projection_coordinate_csv(source, tmp_path / "out", coordinate_set_id="G1")


def test_output_writes_are_atomic_and_leave_no_temporary_files(tmp_path):
    source = tmp_path / "projection.csv"
    _write_projection_csv(source, "G1", "CH01", 1)
    import_projection_coordinate_csv(source, tmp_path / "out", coordinate_set_id="G1")

    leftovers = list((tmp_path / "out").glob(".*.tmp"))
    assert leftovers == []
