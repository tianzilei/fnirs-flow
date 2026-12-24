"""Regression cases from the all-template audit, independent of private fixtures."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.operations import create_default_registry
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters


@pytest.fixture(scope="module")
def run():
    registry = create_default_registry()

    def execute(operation, observations, **params):
        return registry.execute(
            operation, OperationContext(SimpleNamespace(backend_id="mne_nirs"), observations, params)
        )

    return execute


@pytest.mark.parametrize("operation", ["svm", "lda", "decision_tree", "cross_validation", "feature_selection"])
def test_classification_rejects_padded_identifiers(run, operation):
    with pytest.raises(ValueError, match="whitespace"):
        run(operation, np.arange(24).reshape(12, 2), groups=["a", "a "] + list("bcdefghijk"),
            y=[0, 1] * 6, train_groups=["a", "b"])


@pytest.mark.parametrize("coding", ["dummy", "effect", "helmert"])
def test_site_coding_and_reference(run, coding):
    site = np.repeat(["A", "B", "C"], 6)
    x = np.tile([0., 1.], 9)
    y = 1 + 2 * x + 3 * (site == "B") - 2 * (site == "C")
    result = run("site_covariate_glm", y, X=x[:, None], site=site, coding=coding, reference_site="C")
    assert result["site_reference"] == "C"
    assert result["site_indicator_levels"] == ["A", "B"]
    expected = {"dummy": [-1, 2, 2, 5], "effect": [4 / 3, 2, -1 / 3, 8 / 3], "helmert": [4 / 3, 2, 1, 4 / 3]}
    np.testing.assert_allclose(result["params"], expected[coding])
    reduced = run("site_covariate_glm", y, X=x[:, None], site_as_covariate=False)
    np.testing.assert_allclose(reduced["params"], [4 / 3, 2])
    with pytest.raises(ValueError, match="reference_site"):
        run("site_covariate_glm", y, X=x[:, None], site=site, reference_site="missing")


def test_mixed_model_uses_slope_and_ml(run):
    rng = np.random.default_rng(52)
    groups = np.repeat(np.arange(24), 8)
    x = np.tile(np.linspace(-1, 1, 8), 24)
    y = 1 + rng.normal(size=24)[groups] + (2 + rng.normal(size=24)[groups]) * x + rng.normal(0, .2, len(x))
    result = run("linear_mixed_effects_glm", y, X=x[:, None], groups=groups, reml=False, random_slope=True)
    assert not result["reml"]
    assert np.shape(result["random_effects_covariance"]) == (2, 2)
    with pytest.raises(ValueError, match="unstructured"):
        resolve_builtin_parameters("linear_mixed_effects_glm", {"covariance_structure": "autoregressive"})


@pytest.mark.parametrize("noise", ["ols", "ar1"])
def test_glm_reports_actual_design_basis(noise, tmp_path):
    import json

    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.method_details import method_details

    x = np.linspace(-1, 1, 100)
    raw = SimpleNamespace(get_data=lambda: (x + .1 * np.sin(50 * x))[None])
    design = {"hrf_model": "spm", "design_matrix": np.c_[x, np.ones(len(x))], "conditions": ["task"]}
    raw.ch_names = ["test"]
    adapter = MneNirsAdapter(outdir=tmp_path)
    result = adapter.fit_first_level_glm(raw, design, hrf_model="glover", noise_model=noise)
    summary = json.loads(next(tmp_path.glob("*glm_summary.json")).read_text())
    for record in (summary, adapter.provenance.all()[-1]["parameters"],
                   method_details(adapter, 0, "first_level_glm", result, {})):
        assert record["hrf_model"] == "spm" and record["requested_hrf_model"] == "glover"
    assert result["hrf_model"] == "spm" and result["requested_hrf_model"] == "glover"


def test_qc_rejects_duplicates_before_counting_or_indexing():
    from fnirs_flow.processed_hb.windows import (
        aggregate_window_modality_availability,
        extract_processed_hb_channel_window_features,
        ingest_frozen_window_set,
    )

    row = dict(window_id="a", channel_id="ch001", qc_status="pass")
    fail = dict(row, qc_status="fail")
    signal = dict(timestamps_s=np.arange(4), hbo=np.ones((4, 1)), hbr=np.ones((4, 1)), channel_names=["ch001"])
    windows = ingest_frozen_window_set({"windows": [dict(window_id="a", start_s=0, end_s=3)]})
    for rows in ([row, row], [row, fail], [fail, row]):
        with pytest.raises(ValueError, match="Duplicate"):
            aggregate_window_modality_availability(rows)
        with pytest.raises(ValueError, match="Duplicate"):
            extract_processed_hb_channel_window_features(signal, rows, windows)
    with pytest.raises(ValueError, match="input_sha256"):
        extract_processed_hb_channel_window_features(
            signal, [dict(row, input_sha256="a" * 64)], windows, input_sha256="b" * 64,
        )
    for threshold in (-1, 1.1, float("nan")):
        with pytest.raises(ValueError, match="fraction"):
            aggregate_window_modality_availability([row], min_valid_channel_fraction=threshold)


def test_catalogue_limits_options_to_supported_values():
    from fastapi.testclient import TestClient

    from fnirs_flow.api.app import app

    records = TestClient(app).get("/api/atom-templates?include_legacy=true").json()
    options = {t["id"]: t["parameter_options"] for t in records}
    for template in ("ml_model", "cross_validation"):
        assert options[template]["model_type"] == ["svm", "lda", "decision_tree"]
    for model in ("svm", "lda", "decision_tree"):
        assert options[model + "_model"] == {"model_type": [model], "split_strategy": ["subject_wise"]}
    assert options["wtc_connectivity"]["mother_wavelet"] == ["morlet"]
    assert options["inter_brain_connectivity"]["level"] == ["dyad"]
    assert options["cedalion_beer_lambert"]["spectrum"] == ["prahl"]
    assert options["cedalion_optical_density"]["nonpositive_policy"] == ["nan", "raise"]
    assert options["linear_mixed_effects_glm"]["covariance_structure"] == ["unstructured"]
    for method in ("tddr", "spline", "wavelet", "ica", "pca"):
        assert options[method + "_motion_correction"]["method"] == [method]


@pytest.mark.parametrize("op,key,value", [
    ("svm", "model_type", "lda"), ("ml_model", "model_type", "random_forest"),
    ("decision_tree", "split_strategy", "trial_wise"), ("wtc", "mother_wavelet", "dog"),
    ("inter_brain_connectivity", "level", "group"), ("optical_density", "nonpositive_policy", "clip"),
    ("beer_lambert_law", "spectrum", "wray"), ("tddr", "method", "wavelet"),
    ("nuisance_glm", "hrf_model", "fir"), ("iss_reader", "data_type", "time_domain"),
])
def test_unsupported_values_fail_during_parameter_resolution(op, key, value):
    backend = "cedalion" if op in {"beer_lambert_law", "optical_density"} else "mne_nirs"
    with pytest.raises(ValueError, match=key):
        resolve_builtin_parameters(op, {key: value}, backend_id=backend)


def test_point_biserial_requires_a_binary_x(run):
    for x in ([0] * 6, np.arange(6)):
        with pytest.raises(ValueError, match="two distinct"):
            run("point_biserial_correlation", x, y=[0, 1, 3, 2, 5, 4])
    result = run("point_biserial_correlation", [2, 2, 9, 9], y=[0, 0, 1, 1])
    assert result["statistic"] == pytest.approx(1.0)


def test_dependency_status_checks_external_tools_and_optional_packages(monkeypatch):
    import importlib.metadata

    from fastapi.testclient import TestClient

    from fnirs_flow.api.app import app

    original = importlib.metadata.version

    def missing(name):
        if name.lower() in {"neurocombat", "csaps", "mtrenirs-models", "mtrenirs-alignment", "lingam"}:
            raise importlib.metadata.PackageNotFoundError(name)
        return original(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    monkeypatch.delenv("FNIRS_SPM_ROOT", raising=False)
    records = TestClient(app).get("/api/atom-templates?include_legacy=true").json()
    status = {t["id"]: t["operation_contract"]["environment_status"] for t in records}
    for key in ("mara_motion_correction", "combat_harmonization", "atom_combat_harmonization",
                "atom_causal_morph", "atom_direct_lingam", "atom_montage_harmonization",
                "atom_mtrenirs_embedding", "atom_dcm_fnirs"):
        assert status[key] == "needs_dependencies", key


def test_freeze_refuses_missing_artifacts(tmp_path):
    from fnirs_flow.processed_hb.derivatives import freeze_processed_hb_feature_artifacts

    config = tmp_path / "input.json"
    config.write_text("{}")
    with pytest.raises(ValueError, match="channel_window_features"):
        freeze_processed_hb_feature_artifacts(
            tmp_path, config_path=config, input_manifest_path=config, mapping_path=config,
            git_commit="fixture", software_version="fixture", approval_status="approved",
        )
    assert not list(tmp_path.glob("feature_freeze_manifest*"))


def test_validator_atom_returns_the_checked_columns(run):
    columns = [{"name": "age"}, {"name": "hbo", "relative_step": 0}]
    assert run("validate_information_boundary", columns) == columns
    with pytest.raises(ValueError, match="information boundary"):
        run("validate_information_boundary", [{"name": "score", "kind": "target"}])


def test_background_evidence_is_separate_from_method_evidence():
    import csv

    from fnirs_flow.registry.atom_templates import create_method_atom_library
    from fnirs_flow.registry.methodatom_library import PACKAGE_LIBRARY_DIR

    with (PACKAGE_LIBRARY_DIR / "atom_evidence_links.csv").open(encoding="utf-8-sig") as f:
        links = list(csv.DictReader(f))
    for template in create_method_atom_library().all():
        source = template.metadata.get("source_atom_id")
        if not source:
            continue
        related = [r for r in links if r["target_object_id"] == source]
        method = [r for r in related if r["target_object_type"] == "method_atom"]
        confirmed = {r["evidence_ref"] for r in method if r["review_verdict"] == "CONFIRMED"}
        excluded = {r["evidence_ref"] for r in method if r["review_verdict"] != "CONFIRMED"}
        background = {r["evidence_ref"] for r in related if r["target_object_type"] == "background_only"}
        assert set(template.evidence_refs) == confirmed, source
        assert set(template.metadata.get("excluded_evidence_refs", [])) == excluded, source
        assert set(template.metadata.get("background_refs", [])) == background, source
        assert not (confirmed & excluded), source


@pytest.mark.parametrize("operation", ["simplicial_complex", "persistent_homology", "homological_scaffold"])
def test_topology_missing_input_names_port(run, operation):
    for missing in (None, {}):
        with pytest.raises(ValueError, match="input_data"):
            run(operation, missing)


def test_run_supplies_reader_file_but_other_unconnected_inputs_still_warn():
    from fnirs_flow.flow.models import FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library
    from fnirs_flow.validation.graph import validate_graph

    library = create_method_atom_library()
    for template, expected in (("snirf_reader", False), ("optical_density", True)):
        atom = library.create_atom(template, atom_id="target")
        _, warnings, risks = validate_graph(FlowGraph(flow_id="check", flow_atoms=[atom]))
        assert any("not connected" in w for w in warnings) == expected
        assert any(r.code == "ATOM_REQUIRED_INPUT_UNCONNECTED" for r in risks) == expected


def test_ols_task_statistic_is_independent_of_nuisance_scale():
    from fnirs_flow.adapters.mne_nirs_analysis import first_level_glm

    t = np.linspace(-1, 1, 100)
    task = np.sin(6 * t)
    nuisance = task + .1 * np.cos(11 * t)
    y = 1e-6 * (.5 * task + .5 * nuisance + np.sin(19 * t))
    for scale in (1., 1e-7):
        design = {"design_matrix": np.c_[task, np.ones(len(t)), nuisance * scale], "conditions": ["task"]}
        result = first_level_glm(SimpleNamespace(get_data=lambda: y[None]), design)
        assert result["t_stats"][0, 0] == pytest.approx(.52210123487413)


def test_bids_sample_boundaries_do_not_move_negative_events_to_zero(tmp_path):
    from fnirs_flow.data.bids_events import parse_bids_events_tsv

    path = tmp_path / "events.tsv"
    path.write_text("onset\tduration\ttrial_type\n256.256\t0\tA\n-0.125\t0\tB\n")
    events, _ = parse_bids_events_tsv(str(path), 3.90625)
    assert events[:, 0].tolist() == [1001, -1]


def test_prepared_dcm_requires_the_supported_solver(monkeypatch, tmp_path):
    import sys

    from fnirs_flow.execution.spm_batch import dcm_runtime_configured

    (tmp_path / "spm.m").touch()
    (tmp_path / "toolbox/dcm_fnirs").mkdir(parents=True)
    monkeypatch.setenv("FNIRS_SPM_ROOT", str(tmp_path))
    monkeypatch.setenv("FNIRS_MATLAB", sys.executable)
    monkeypatch.delenv("FNIRS_SPM_DCM_SOLVER", raising=False)
    assert not dcm_runtime_configured(prepared=True)
    (tmp_path / "spm_nlsi_GN.m").write_text("unsupported revision")
    assert not dcm_runtime_configured(prepared=True)
