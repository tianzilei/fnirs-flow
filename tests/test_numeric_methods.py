"""Independent tests of saved model descriptions, runtime labels and file resolution."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from fnirs_flow.execution import analysis_methods as a
from fnirs_flow.execution import processed_hb_preflight as p
from fnirs_flow.execution import processed_hb_runtime as r
from fnirs_flow.flow.research_parameters import CHOICES, STRUCTURED
from fnirs_flow.reporting import analysis_methods as m


def step(op, **kw):
    return m.MethodStep("test", op, "mne_nirs", "run", kw, ())


@pytest.mark.parametrize(
    "params,phrase",
    [
        (dict(design="butterworth", l_freq=0.025, h_freq=0.125), "Butterworth"),
        (dict(filter_type="notch", freqs=[60]), "60"),
        (dict(filter_type="notch"), "notch"),
        (dict(filter_type="lowpass", h_freq=0.05), "0.05"),
        ({}, "temporally"),
    ],
)
def test_filter_description(params, phrase):
    assert phrase in m._filter(params)


@pytest.mark.parametrize(
    "op,params,term",
    [
        ("hb_stimulus_inference", dict(score_mode="cbsi", short_regression="nearest", min_projection_sd=0), "nearest"),
        ("hb_stimulus_inference", dict(short_regression="nearest"), "HbO"),
        ("bad_channel_detection", dict(sci_threshold=0.8, cv_threshold=0.3, snr_threshold=7), "0.8"),
        ("motion_correction", {}, "Motion"),
        ("short_channel_regression", dict(method="joint_ols", short_channel_threshold=0.01), "0.01"),
        ("short_channel_pca_design", dict(n_components=3), "3"),
        ("block_averaging", {}, "averaged"),
        ("block_averaging", dict(baseline_window=[-3, 0], response_window=[0, 12]), "12"),
        ("group_design_matrix", dict(design_type="mixed_effects"), "not recorded"),
    ],
)
def test_recorded_methods(op, params, term):
    assert term in m._describe(step(op, **params))[0]


def test_glm_details():
    s = step("build_design_matrix", drift_order=2, high_pass=0.03)
    text = m._additional_details(s)
    assert "order 2" in text and "0.03" in text
    assert "execution-5" in m.render_methods("test", [s], 1, [], [], attempt_id="execution-5")
    assert "completed" in m._contrast({})
    for weights in ([0, 0], [-1, 1]):
        result = m._contrast(dict(contrasts=[dict(name="diff", conditions=["A", "B"], weights=weights)]))
        assert ("×" in result) == bool(any(weights))


def test_plan_and_group_redaction(tmp_path):
    assert not a.plan_methods_text(tmp_path)
    dag = tmp_path / "execution_dag.json"
    for value in ("{", "[]"):
        dag.write_text(value)
        assert not a.plan_methods_text(tmp_path)
    assert a._public("a@b") == "(omitted)"
    assert a._step({"operation": "unknown", "parameters": [1]}).settings == {}
    assert (
        "h_freq"
        not in a._step({"operation": "filtering", "parameters": dict(filter_type="notch", h_freq=0.5)}).settings
    )
    name = next(iter(STRUCTURED))
    key = next(k for k in CHOICES if k != "method")
    choice = next(iter(CHOICES[key]))
    assert a._research_settings({key: choice})[key] == choice
    assert a._research_settings(dict(method="spm_prepared_fisher"))["method"] == "spm_prepared_fisher"
    assert a._research_settings({name: "[{}]"})[name + "_count"] == 1
    for code in ["A" * 64, "zz"]:
        v = a._research_settings({name: dict(array_file="test", sha256=code)})
        assert (name + "_sha256" in v) == (len(code) == 64)
    assert name + "_count" not in a._research_settings({name: "["})
    (tmp_path / "group_design_spec.json").write_text(json.dumps(dict(design_type="mixed_effects", rank=3)))
    (tmp_path / "group_glm_results.csv").touch()
    (tmp_path / "group_contrasts.json").write_text(json.dumps([None, dict(name="identifying", weights=[1, 2])]))
    items = []
    a._add_group_settings(items, tmp_path)
    assert len(items) == 3
    assert "identifying" not in str(items)
    (tmp_path / "multiple_comparison_results.csv").write_text(
        "correction_method,family_scope\nfdr_bh,features_x_contrasts\n"
    )
    a._add_group_settings(items, tmp_path)
    assert len(items) == 4
    assert items[-1].settings["correction_method"] == "fdr_bh"


@pytest.mark.parametrize(
    "prefix,stage",
    [
        ("TIME_", "timestamp"),
        ("HBT_", "signal"),
        ("EVENT_", "event"),
        ("DESIGN_", "design"),
        ("COVARIANCE_", "covariance"),
        ("CONTRAST_", "contrast"),
        ("OTHER", "solver"),
    ],
)
def test_reason_classification(prefix, stage):
    assert r._failure_stage(prefix, parser_completed=False) == "parser"
    assert r._failure_stage(prefix, parser_completed=True) == stage


def test_provenance_and_actual_marker():
    rec = SimpleNamespace(task_values=None, mark_values=None, native_timestamps_s=np.array([0.0, 1.0, 2.0]))
    assert r._task_mark_observation(rec, 1) == "unavailable"
    rec.mark_values = ["0", " ", "M"]
    assert r._task_mark_observation(rec, 1.1) == "mark=<blank>"
    assert r._task_mark_observation(rec, 1.8) == "mark=M"
    line = r._portable_execution_command(["run", "--file=/local/private/data.txt", "/local/private/table.csv"])
    assert "private" not in line and "data.txt" in line and "table.csv" in line
    with patch.object(r.subprocess, "run", side_effect=OSError):
        assert r._git_commit() == "unavailable"


@pytest.mark.parametrize("unsafe", ["../file", "a\\b", "/file", "redirect", "a/missing"])
def test_package_resolution(tmp_path, unsafe):
    root = tmp_path / "data"
    root.mkdir()
    table = root / "o.csv"
    table.touch()
    (root / "redirect").symlink_to(tmp_path)
    compiled = tmp_path / "p" / "c"
    compiled.mkdir(parents=True)
    assert p._resolve_within(root, unsafe, allow_basename=True) is None
    for name in ("external-data://dataset/a/o.csv", "o.csv", str(table)):
        assert p._resolve(name, root) == table
        assert p._resolve_manifest_artifact(name, compiled, root) == table
    with pytest.raises(FileNotFoundError):
        p._resolve("external-data://dataset", root)
    with pytest.raises(FileNotFoundError):
        p._resolve_manifest_artifact(str(root / "absent"), compiled, None)
    with pytest.raises(FileNotFoundError):
        p._resolve_manifest_artifact("not-there", compiled, root)
