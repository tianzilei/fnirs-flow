"""End-to-end failure accounting and numerical contracts for frozen Hb operations."""

import csv
import json
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace as Obj

import numpy as np
import pytest

from fnirs_flow.adapters.vendor_processed_hb import parse_vendor_processed_hb
from fnirs_flow.data.frozen_events import ingest_frozen_events
from fnirs_flow.data.frozen_manifest import _window_reference
from fnirs_flow.execution import processed_hb_handlers as h
from fnirs_flow.execution import processed_hb_pipeline as pipeline
from fnirs_flow.execution.processed_hb_acceptance import write_processed_hb_acceptance_report
from tests.test_processed_hb_v130_features import R
from tests.test_processed_hb_windows import _project
from tests.test_vas_paired_inference import inputs
from tests.test_vendor_processed_hb import _write


def ctx(raw, **p):
    return Obj(raw=raw, parameters={**p, "_inputs": {"private": True}})


@pytest.mark.parametrize(
    "operation",
    [
        "regularize_processed_hb_time",
        "compile_processed_hb_designs",
        "fit_processed_hb_first_level",
        "estimate_full_contrasts",
        "write_processed_hb_derivatives",
    ],
)
def test_project_markers_require_and_preserve_payload(operation):
    handler = getattr(h, operation + "_handler")
    payload = {"beta": np.array([1.0, -1.0])}
    assert handler(ctx(payload)) is payload
    with pytest.raises(ValueError, match=operation):
        handler(ctx(None))


def test_half_open_windows_are_preserved_through_qc_and_features():
    payload = dict(windows=[dict(window_id="a", start_s=0, end_s=1)], config_sha256="stale")
    ws = h.ingest_frozen_window_set_handler(ctx(payload))
    (win,) = ws.windows
    assert win.contains(0) and not win.contains(1)
    assert ws.as_dict()["windows"] == [win.as_dict()]
    assert ws.as_dict()["config_sha256"] == ws.config_sha256 != "stale"
    r = R()
    r.source.channels = [Obj(channel="ch-1"), Obj(channel="ch-2")]
    rows = h.evaluate_processed_hb_window_qc_handler(ctx(r, windows=ws))
    assert len(rows) == 2 and all(row["actual_sample_count"] == 2 for row in rows)
    (availability,) = h.aggregate_window_modality_availability_handler(ctx(rows))
    assert availability["fnirs_available"] and availability["valid_channel_fraction"] == 1
    features = h.extract_processed_hb_channel_window_features_handler(
        ctx(r, windows=ws, qc_rows=rows, feature_names=["mean"])
    )
    assert sorted(row["feature_value"] for row in features) == [-2.5, -1.5, 1.5, 2.5]


@pytest.mark.parametrize("edge", [True, False])
def test_bool_is_not_a_time(edge):
    with pytest.raises(ValueError):
        h.ingest_frozen_window_set_handler(ctx(dict(window_id="w", start_s=edge, end_s=3)))


def test_provenance_and_missing_package_versions(tmp_path, monkeypatch):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(metadata, "version", missing)
    out = h.run_continuous_vas_models_handler(ctx(inputs()))
    assert out["provenance"]["dependency_versions"]["scipy"] == "not-installed"
    assert out["provenance"]["software_version"]
    folder = tmp_path / "out"
    paths = h.write_processed_hb_ml_derivatives_handler(ctx(folder))
    assert paths["availability"].read_text() == ""
    proof = tmp_path / "source"
    proof.write_text("reference")
    freeze = h.freeze_processed_hb_feature_artifacts_handler(
        ctx(
            folder,
            config_path=proof,
            mapping_path=proof,
            input_manifest_path=proof,
            git_commit="abc",
            software_version="1",
            random_seed=2,
        )
    )
    assert set(json.loads(freeze.read_text())["dependency_versions"].values()) == {"not-installed"}


def test_outer_groups_and_temporal_leakage():
    raw = dict(X=np.arange(6.0)[:, None], y=np.arange(6.0), groups=list("abcdef"))
    result = h.nested_grouped_regression_handler(ctx(raw, inner_folds=2, alphas=[0.1]))
    assert np.isfinite(result["predictions"]).all() and len(result["folds"]) == 6
    for fold in result["folds"]:
        assert set(fold["outer_train_groups"]).isdisjoint(fold["outer_test_groups"])
    with pytest.raises(ValueError, match="inner_folds"):
        h.nested_grouped_regression_handler(ctx(raw, inner_folds=2.9))
    with pytest.raises(ValueError, match="available_at"):
        h.validate_information_boundary_handler(ctx([dict(name="rate", available_at="later")]))


def test_invalid_timing_does_not_disappear_from_audit(tmp_path):
    f = tmp_path / "data.txt"
    _write(f, end_time="invalid")
    _, qc = parse_vendor_processed_hb(f)
    assert "HEADER_END_TIME_MISMATCH" in qc.warnings
    t = tmp_path / "events.tsv"
    t.write_text("fnirs_record_id\tonset\tduration\ttrial_type\twindow_id\nR\tbad\t1\ttap\tw\n")
    with pytest.raises(ValueError, match="invalid event timing for w"):
        ingest_frozen_events(t, "R")
    invalid = "external-data://id/../../../unrelated.json"
    assert _window_reference(dict(window_set_uri=invalid), t, tmp_path) == (invalid, "")


@pytest.fixture
def project(tmp_path):
    result, _, _ = _project(tmp_path, [(20, 30)])
    assert result["successful_record_pairs"] == 1
    return tmp_path / "compiled"


@pytest.mark.parametrize("fault", ["missing", "parse", "contrast", "mapping", "cancel"])
def test_fault_accounting_cannot_inherit_old_results(tmp_path, project, monkeypatch, fault):
    f = tmp_path / "signal.txt"
    if fault == "missing":
        f.unlink()
        dry = pipeline.dry_run_processed_hb(project)
        assert dry["counts"] == dict(total=1, eligible=0, missing=1)
    if fault == "parse":

        def removed(*args, **kwargs):
            f.unlink()
            raise OSError("DISCONNECTED: source lost")

        monkeypatch.setattr(pipeline, "parse_vendor_processed_hb", removed)
    if fault == "mapping":
        (tmp_path / "mapping.csv").unlink()
    if fault == "contrast":

        def invalid(*a, **kw):
            raise ValueError("SINGULAR: nonestimable contrast")

        monkeypatch.setattr(pipeline, "estimate_contrast", invalid)
    if fault == "cancel":
        checks = iter([False, False, True])
        with pytest.raises(pipeline.ExecutionCancelledError):
            pipeline.run_processed_hb(project, tmp_path, cancel_check=lambda: next(checks, True))
        return
    response = pipeline.run_processed_hb(project, tmp_path)
    root = Path(response["derivatives"])
    with (root / "exclusion_manifest.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    expected = {
        "missing": "SIGNAL_FILE_MISSING",
        "mapping": "CHANNEL_MAPPING_MISSING",
        "parse": "DISCONNECTED",
        "contrast": "SINGULAR",
    }[fault]
    assert expected in {r["reason_code"] for r in rows}
    if fault != "mapping":
        assert response["successful_record_pairs"] == 0
    report = write_processed_hb_acceptance_report(tmp_path, tmp_path / "audit" / "result.json")
    assert not json.loads(report.read_text())["release_ready"]


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"random_seed": None}, "seed"),
        ({"random_seed": True}, "seed"),
        ({"random_seed": [17]}, "seed"),
        ({"random_seed": -1}, "seed"),
        ({"allow_reduced_resampling_for_testing": "false"}, "RESAMPLING"),
        ({"minimum_gain_mae": False}, "MINIMUM_GAIN"),
        ({"vas_min": False}, "RANGE"),
    ],
)
def test_vas_rejects_ambiguous_settings(changes, reason):
    with pytest.raises(ValueError, match=reason):
        h.run_continuous_vas_models_handler(ctx({**inputs(), **changes}))


def test_vas_numpy_seed_is_portable_and_replayable():
    a, b = [h.run_continuous_vas_models_handler(ctx({**inputs(), "random_seed": seed})) for seed in (np.int64(17), 17)]
    assert a["comparisons"] == b["comparisons"]
    assert a["config_hash"] == b["config_hash"]
    assert type(a["provenance"]["random_seed"]) is int


@pytest.mark.parametrize("seed", [True, [1], 1.5])
def test_grouped_regression_rejects_non_integer_seeds(seed):
    raw = dict(X=np.arange(6.0)[:, None], y=np.arange(6.0), groups=list("abcdef"))
    with pytest.raises(ValueError, match="seed"):
        h.nested_grouped_regression_handler(ctx(raw, inner_folds=2, random_state=seed))


@pytest.mark.parametrize("field,value", [("permutation", 10000.25), ("cluster_bootstrap", float("inf"))])
def test_resampling_certification_requires_real_counts(tmp_path, field, value):
    from fnirs_flow.processed_hb.vas import write_continuous_vas_derivatives

    comparison = {"permutation": {"n": 10000}, "cluster_bootstrap": {"n": 2000}}
    comparison[field]["n"] = value
    result = {"comparisons": {"M3_vs_M0-static": comparison}, "resampling_standard_met": True}
    with pytest.raises(ValueError, match="RESAMPLING"):
        write_continuous_vas_derivatives(tmp_path, result)
    assert not list(tmp_path.iterdir())
