"""Executable fixtures for literature-derived signal and model atoms."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
from fnirs_flow.adapters.mne_nirs_analysis import first_level_glm
from fnirs_flow.execution.dag_scheduler import resolve_edge_dependency
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters
from fnirs_flow.registry.atom_templates import create_method_atom_library

pytestmark = pytest.mark.full


def _run(operation, adapter, raw=None, **parameters):
    return create_default_registry().execute(operation, OperationContext(adapter, raw, parameters))


def _od():
    mne = pytest.importorskip("mne")
    time = np.arange(300) / 10
    carrier = np.sin(2 * np.pi * 1.1 * time)
    names = ["S1_D1 760", "S1_D1 850", "S2_D2 760", "S2_D2 850"]
    info = mne.create_info(names, 10.0, "fnirs_od")
    for channel, wavelength in zip(info["chs"], (760, 850, 760, 850), strict=True):
        channel["loc"][9] = wavelength
    return mne.io.RawArray(np.vstack((carrier, carrier, carrier, -carrier)), info, verbose=False)


def _hb():
    mne = pytest.importorskip("mne")
    time = np.arange(100) / 10
    task = np.linspace(-1.0, 1.0, time.size)
    nuisance = np.sin(time) + 0.4 * task
    info = mne.create_info(["S1_D1 hbo", "S1_D1 hbr", "S2_D2 hbo"], 10.0, ["hbo", "hbr", "hbo"])
    for channel, distance in zip(info["chs"], (0.008, 0.008, 0.03), strict=True):
        channel["loc"][3:9] = [0, 0, 0, distance, 0, 0]
    raw = mne.io.RawArray(np.vstack((nuisance, 2 * nuisance, 2 * task + 4 * nuisance + 0.5)), info, verbose=False)
    design = {
        "design_matrix": np.column_stack((task, np.ones_like(task))),
        "regressor_names": ["task", "constant"],
        "conditions": ["task"],
    }
    return raw, design


def test_cardiac_coupling_reference_and_artifact(tmp_path):
    adapter = MneNirsAdapter(outdir=tmp_path)
    report = _run(
        "cardiac_coupling_report", adapter, _inputs={"od_data": _od()},
        band_low_hz=0.5, band_high_hz=2.5, window_seconds=10, step_seconds=10,
    )
    coupled = report["channels"]["S1_D1"]
    inverted = report["channels"]["S2_D2"]
    assert [item["start_seconds"] for item in coupled] == [0, 10, 20]
    np.testing.assert_allclose([item["sci"] for item in coupled], 1)
    np.testing.assert_allclose([item["sci"] for item in inverted], -1)
    assert all(item["peak_spectrum_power"] > 0.1 for item in coupled)
    np.testing.assert_allclose(
        [item["peak_spectrum_power"] for item in coupled],
        [item["peak_spectrum_power"] for item in inverted],
    )
    assert report["spectrum_scaling"] == "spectrum"
    longer = _run(
        "cardiac_coupling_report", MneNirsAdapter(), _inputs={"od_data": _od()},
        band_low_hz=0.5, band_high_hz=2.5, window_seconds=20, step_seconds=20,
    )
    np.testing.assert_allclose(
        longer["channels"]["S1_D1"][0]["peak_spectrum_power"], coupled[0]["peak_spectrum_power"], rtol=0.01,
    )
    assert any(record.step_id == "cardiac_coupling_report" and record.sha256 for record in adapter.artifacts.all())


def test_cardiac_coupling_rejects_nyquist_and_incomplete_pairs():
    adapter = MneNirsAdapter()
    parameters = dict(band_low_hz=0.5, band_high_hz=5, window_seconds=10, step_seconds=10)
    with pytest.raises(ValueError, match="Nyquist"):
        _run("cardiac_coupling_report", adapter, _inputs={"od_data": _od()}, **parameters)
    parameters["band_high_hz"] = 2.5
    with pytest.raises(ValueError, match="two different"):
        _run("cardiac_coupling_report", adapter, _inputs={"od_data": _od().pick(["S1_D1 760"])}, **parameters)


def test_pooled_pca_reference_and_dag_input(tmp_path):
    raw, design = _hb()
    adapter = MneNirsAdapter(outdir=tmp_path)
    adjusted = _run(
        "short_channel_pca_design", adapter, _inputs={"haemoglobin": raw}, design_matrix=design,
        short_channel_threshold=0.01, n_components=1,
    )
    assert adjusted["regressor_names"] == ["task", "constant", "short_channel_pc_1"]
    assert adjusted["short_channel_pca"]["rank"] == 1
    params = {}
    fit = {"operation": "first_level_glm"}
    resolve_edge_dependency(
        "fit", fit, params, {"adjusted": adjusted}, {"adjusted"},
        {"adjusted": {"operation": "short_channel_pca_design"}},
    )
    result = first_level_glm(raw, params["design_matrix"])
    assert result["channel_indices"] == [2]
    expected_intercept = 0.5 + 4 * raw.get_data()[0].mean()
    np.testing.assert_allclose(result["betas"][0, :2], [2, expected_intercept])
    assert result["data_quality"]["excluded_channel_indices"] == [0, 1]
    with pytest.raises(ValueError, match="same haemoglobin recording"):
        first_level_glm(raw.copy().reorder_channels(raw.ch_names[::-1]), adjusted)
    assert any(record.step_id == "short_channel_pca_design" and record.sha256 for record in adapter.artifacts.all())


def test_pooled_pca_rejects_unidentifiable_components_and_wrong_design():
    raw, design = _hb()
    adapter = MneNirsAdapter()
    params = {"_inputs": {"haemoglobin": raw}, "short_channel_threshold": 0.01}
    with pytest.raises(ValueError, match="only 1 are identifiable"):
        _run("short_channel_pca_design", adapter, design_matrix=design, n_components=2, **params)
    design["design_matrix"] = np.column_stack((raw.get_data()[0], np.ones(100)))
    with pytest.raises(ValueError, match="rank deficient"):
        _run("short_channel_pca_design", adapter, design_matrix=design, n_components=1, **params)


@pytest.mark.parametrize("operation", ["cardiac_coupling_report", "short_channel_pca_design"])
def test_research_method_requires_parameters_and_carries_ports_and_evidence(operation):
    atom = create_method_atom_library().create_atom("atom_" + operation)
    assert atom is not None and atom.evidence_refs
    assert atom.template_snapshot["metadata"]["evidence_conditions"]["applicable_when"]
    assert {port.direction for port in atom.ports} == {"in", "out"}
    assert all(value is None for value in atom.config.values())
    with pytest.raises(ValueError):
        resolve_builtin_parameters(operation, atom.config)


@pytest.mark.parametrize("method", ["linear", "joint_ols"])
def test_existing_short_channel_reference_and_provenance(tmp_path, method):
    raw, _ = _hb()
    adapter = MneNirsAdapter(outdir=tmp_path)
    result = _run(
        "short_channel_regression", adapter, raw=raw,
        short_channel_threshold=0.01, method=method, require_short_channels=True,
    )
    data = raw.get_data()
    if method == "linear":
        expected = data[2]
        for short_signal in data[:2]:
            centered_short = short_signal - short_signal.mean()
            slope = np.dot(expected - expected.mean(), centered_short) / np.dot(centered_short, centered_short)
            expected = expected - slope * len(expected) / (len(expected) - 1) * short_signal
    else:
        nuisance = (data[:2] - data[:2].mean(axis=1, keepdims=True)).T
        expected = data[2] - nuisance @ np.linalg.lstsq(nuisance, data[2], rcond=None)[0]
    np.testing.assert_allclose(result.get_data()[:2], data[:2])
    np.testing.assert_allclose(result.get_data()[2], expected, atol=1e-12)
    receipt = next(record for record in adapter.artifacts.all() if record.step_id == "short_channel_regression")
    assert receipt.artifact_type == "HaemoglobinData"
    provenance = next(step for step in adapter.provenance.all() if step["step_id"] == "short_channel_regression")
    assert provenance["parameters"]["method"] == method


def test_short_channel_pca_units_do_not_change_ols_inference():
    raw, design = _hb()
    t = np.linspace(-1.0, 1.0, 100)
    a = np.sin(6 * t)
    b = a + 0.1 * np.cos(11 * t)
    design["design_matrix"][:, 0] = a
    response = 1e-6 * (0.5 * a + 0.5 * b + np.sin(19 * t))
    results = []
    for units in (1.0, 1e-8):
        raw = type(raw)(np.vstack((units * b, 2 * units * b, response)), raw.info, verbose=False)
        adjusted = _run(
            "short_channel_pca_design", MneNirsAdapter(), _inputs={"haemoglobin": raw}, design_matrix=design,
            short_channel_threshold=0.01, n_components=1,
        )
        results.append(first_level_glm(raw, adjusted))
    np.testing.assert_allclose(results[0]["t_stats"][0, 0], 0.522101234874, rtol=1e-8)
    np.testing.assert_allclose(results[1]["t_stats"][0, 0], results[0]["t_stats"][0, 0], rtol=1e-8)
    np.testing.assert_allclose(results[1]["betas"][0, 0], results[0]["betas"][0, 0], rtol=1e-8)
