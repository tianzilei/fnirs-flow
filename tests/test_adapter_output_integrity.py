"""Numerical and structural checks for derived QC and NIRS-SPM reports."""

import csv

import numpy as np
import pytest

from fnirs_flow.adapters.backend_registry import BackendLoadError, BackendRegistry
from fnirs_flow.adapters.nirs_spm_tools import inspect_nirs_spm_headers, split_probe_layout_csv
from fnirs_flow.adapters.qc_metrics import QCMetricsCalculator, QCThresholds
from fnirs_flow.adapters.roi_mapping import ROIDefinition, ROIMappingManager, aggregate_roi_data
from fnirs_flow.adapters.vendor_processed_hb import ProcessedHbParseError, _decode


def test_header_inspection_resolves_ambiguous_channel_count(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    out = tmp_path / "reports"
    with pytest.raises(ValueError, match="HEADER_EMPTY"):
        inspect_nirs_spm_headers("data", out, base_dir=tmp_path)
    empty = folder / "empty.TXT"
    empty.touch()
    with pytest.raises(ValueError, match="HEADER_EMPTY_FILE"):
        inspect_nirs_spm_headers(folder, out)
    empty.write_text("[Patient]\nID\tprobe-id\n")
    sub = folder / "sub"
    sub.mkdir()
    (sub / "dual.TXT").write_text(
        "Name\tstudy-a\n[Condition]\nWavelengths 760.0 850.0\nGain 1.01\n"
        "(1,1) (1,2) (1,3)\nTime(s) Task Mark Count\n0 0 0 0 1 2 3 4 5 6\n"
    )
    result = inspect_nirs_spm_headers("data", out, base_dir=tmp_path, include_subject_id=True)
    summary = result["output"]
    assert summary["valid_headers"] == 1 and summary["files"] == 2
    first, second = summary["reports"]
    assert first["subject_id"] == "probe-id" and first["inferred_channels"] == 0
    assert first["issues"] == "data_line_not_found;data_preview_not_found;channel_pairs_not_found"
    assert second["inferred_channels"] == 3 and second["wavelengths"] == [760, 850]
    assert second["data_line_number"] == 7 and second["measurement_columns"] == 6
    with result["artifact_paths"][0].open(encoding="utf-8-sig") as stream:
        assert list(csv.DictReader(stream))[1]["inferred_channels"] == "3"


@pytest.mark.parametrize(
    "line,problem",
    [
        ("0 0 0 0 1 2 3 4 5", "measurement_count"),
        ("0 0 0 0 NaN 2 3 4", "invalid_preview"),
        ("Time(sec) Task Event Count 1 2 3 4", "data_preview_not_found"),
        ("0 0 0 0 1 2 3 4 5 6 7 8", "measurement_count"),
    ],
)
def test_header_invalid_preview_not_accepted(tmp_path, line, problem):
    f = tmp_path / "run.TXT"
    f.write_text("[Data Line] 3\n(1,1) (2,2)\n" + line + "\n")
    summary = inspect_nirs_spm_headers(f, tmp_path)["output"]
    assert not summary["valid_headers"]
    assert problem in summary["reports"][0]["issues"]


@pytest.mark.parametrize(
    "body,options,problem",
    [
        ("layout,x,y,z\n", {}, "EMPTY"),
        ("layout,x,z\nS1,1,2", {}, "COLUMNS"),
        ("layout,x,y,z\nS1,1,2,3", dict(coordinate_columns=["x", "y"]), "COLUMNS"),
        ("layout,x,y,z\nS1,1,2,3", dict(coordinate_columns=["x", "x", "y"]), "COLUMNS"),
        ("layout,x,y,z,X\nS1,1,2,3,4", {}, "COLUMNS"),
        ("layout,x,y,z\nS1,1,2,3\ns1,2,3,4", {}, "DUPLICATE"),
        ("layout,x,y,z\nS1,1,NaN,3", {}, "COORDINATE"),
        ("layout,x,y,z\nS1,1,2", {}, "COORDINATE"),
        ("layout,x,y,z\nS1,1,2,wrong", {}, "COORDINATE"),
    ],
)
def test_bad_layout_is_rejected_before_export(tmp_path, body, options, problem):
    source = tmp_path / "layout.csv"
    source.write_text(body)
    with pytest.raises(ValueError, match=problem):
        split_probe_layout_csv(source, tmp_path / "out", **options)
    assert not (tmp_path / "out").exists()


def test_roi_precision_and_identity():
    manager = ROIMappingManager()
    mapping = manager.create_from_template("m", "motor")
    labels = ["a", "b", "c"]
    assert manager.assign_channels("m", "right_motor", labels)
    labels.clear()
    region = mapping.rois[1]
    assert region.channels == ["a", "b", "c"] and not mapping.rois[0].channels
    values = aggregate_roi_data({"a": [1e16, 1e308], "b": [1.0, 1e308], "c": [-1e16, 1e308]}, region)
    assert values == [1 / 3, 1e308]
    region.channels = ["a", "b"]
    region.aggregation = "median"
    assert aggregate_roi_data({"a": [1e308], "b": [1e308]}, region) == [1e308]


@pytest.mark.parametrize(
    "channels,values,aggregation",
    [(["a", "a"], [1.0], "mean"), (["a"], [np.inf], "median"), (["a"], [0.0], "unrecognised")],
)
def test_invalid_roi_never_falls_back_to_mean(channels, values, aggregation):
    roi = ROIDefinition(roi_id="x", name="x", channels=channels)
    roi.aggregation = aggregation
    with pytest.raises(ValueError, match="ROI"):
        aggregate_roi_data({"a": values}, roi)


def test_backend_fallback_path_and_cache():
    reg = BackendRegistry()
    assert not reg.is_available("absent")
    reg.register("calc", "fnirs_flow.adapters.qc_metrics.QCMetricsCalculator")
    assert reg.is_available("calc")
    assert reg.load("calc") is reg.get("calc") is QCMetricsCalculator
    reg.register("calc", "missing_dependency_xyz.module:Class")
    assert not reg.is_available("calc")
    assert reg.get("calc") is None
    cause = ImportError("library mismatch")
    assert "library mismatch" in str(BackendLoadError("calc", "module:Class", cause))


def test_invalid_configurations():
    with pytest.raises(ValueError):
        QCThresholds(sd_distance_max=np.inf)
    with pytest.raises(ProcessedHbParseError, match="encoding"):
        _decode(b"ok", "unknown-encoding")
    assert _decode(b"signal", "")[0] == "signal"


def test_header_preview_uses_first_row(tmp_path):
    f = tmp_path / "record.TXT"
    f.write_text("[Data Line] 3\n(1,1)\n0 0 0 0 bad 2\n1 0 0 0 1 2\n")
    report = inspect_nirs_spm_headers(f, tmp_path)["output"]["reports"][0]
    assert "invalid_preview" in report["issues"]
