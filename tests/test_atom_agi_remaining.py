"""Numerical and compiled-contract checks for the outstanding scientific routes."""

from __future__ import annotations

from itertools import product
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.registry.atom_templates import create_method_atom_library
from tests.reference_probe import CompiledProbe
from tests.test_atom_agi_learning import Backend

_TEMPLATES = {
    "atom_mixed_anova": "mixed_anova",
    "wtc_connectivity": "wtc",
    "mara_motion_correction": "mara",
    "inter_brain_connectivity": "inter_brain_connectivity",
}


def _mixed_case():
    values = [
        1.2,
        2.5,
        3.0,
        2.1,
        2.8,
        3.1,
        3.3,
        3.9,
        3.5,
        1.7,
        2.1,
        4.9,
        3.0,
        3.4,
        4.5,
        3.9,
        4.0,
        5.1,
        2.8,
        3.3,
        5.0,
        4.1,
        4.4,
        4.8,
    ]
    rows = [
        {"id": i // 3, "group": "A" if i < 12 else "B", "condition": i % 3, "value": value}
        for i, value in enumerate(values)
    ]
    return rows, {
        "value_column": "value",
        "within_factor": "condition",
        "between_factor": "group",
        "subject_column": "id",
        "correction": "none",
    }


def _wtc_case():
    time = np.arange(256) / 4
    a = np.sin(2 * np.pi * 0.25 * time) + 0.35 * np.sin(2 * np.pi * 0.10 * time)
    b = np.cos(2 * np.pi * 0.25 * time) + 0.25 * np.cos(2 * np.pi * 0.14 * time)
    return np.vstack([a, b]), {"sfreq": 4.0, "band_hz": [0.12, 0.4]}


def _mara_case():
    x = np.array([[1.0, 1.0, 1.0, 1.0, 6.0, 9.0, 8.0, 9.0, 10.0, 4.0, 4.0, 5.0, 6.0]])
    mask = np.zeros(x.shape[1], dtype=bool)
    mask[4:9] = True
    return x, {"artifact_mask": mask.tolist(), "sfreq": 10.0, "smoothing": 0.0}


def _dyad_case():
    time = np.arange(8) / 4
    a = [[1.2, 2.4, 1.0, -1.2, 0.3, 0.7, 3.2, -0.1], [-1.0, 1.2, 2.3, 0.7, 1.0, -0.4, -1.3, 0.2]]
    b = [[0.9, 2.1, 0.7, -0.9, 0.3, 0.3, 2.9, -0.4], [1.8, -0.2, -0.6, -1.9, -0.3, 0.6, 0.1, 1.5]]
    rows = [
        {
            "dyad_id": "pair-01",
            "participant_a": "sub-1",
            "participant_b": "sub-2",
            "a": a,
            "b": b,
            "time_a": time.tolist(),
            "time_b": time.tolist(),
        }
    ]
    return rows, {"surrogate": "circular_shift", "n_permutations": 8, "exact": True}


def _assert_reference(execute, operation):
    if operation == "mixed_anova":
        rows, config = _mixed_case()
        result = execute(operation, rows, **config)
        # R 4.x base aov(y ~ g*w + Error(id/w)); table y, g, w, id defined in _mixed_case.
        expected = (
            (11.58406740712372, 0.01443293762773601),
            (12.1075066012825445, 0.001323596436075985),
            (0.2523576009053187, 0.780988513074428847),
        )
        for name, (statistic, p_value) in zip(("between", "within", "interaction"), expected, strict=True):
            assert result[name]["f"] == pytest.approx(statistic, rel=1e-12)
            assert result[name]["p_value"] == pytest.approx(p_value, rel=1e-12)
        corrected = execute(operation, rows, **{**config, "correction": "greenhouse_geisser"})
        # From the eigenvalues of the projected pooled within-group residual covariance.
        assert corrected["epsilon"] == pytest.approx(0.5629274240406933, rel=1e-12)
        assert corrected["interaction"]["tested_df2"] == pytest.approx(12 * corrected["epsilon"])
        assert corrected["interaction"]["p_value"] == pytest.approx(0.658949950410859, rel=1e-12)
    elif operation == "wtc":
        raw, config = _wtc_case()
        result = execute(operation, raw, **config)
        spectrum = result["wtc_spectrum"]
        (pair,) = spectrum["pairs"]
        # PyCWT 0.4.0b0 wct(*raw, dt=0.25, dj=1/12, s0=0.5/Morlet(6).flambda(), sig=False).
        # Phase uses angle(Morlet(6).smooth(Wa * Wb.conj() / scales[:, None], dt, dj, scales))
        # with Wa and Wb computed by PyCWT cwt from individually standardized input.
        assert spectrum["coi_period_s"][0] == pytest.approx(0.09130902107314805)
        assert spectrum["frequency_hz"][36] == pytest.approx(0.25)
        assert pair["coherence"][36, 96] == pytest.approx(0.9962526562413582, abs=1e-10)
        assert pair["phase_rad"][36, 96] == pytest.approx(-1.5709644131158824, abs=1e-10)
        assert spectrum["phase_estimator"] == "angle_of_smoothed_cross_wavelet"
        assert np.isnan(pair["coherence"][36, 0]) and not spectrum["inside_coi"][36, 0]
        assert result["connectivity_matrix"][0, 1] == pytest.approx(0.8267956505830788)
    elif operation == "mara":
        pytest.importorskip("csaps")
        raw, config = _mara_case()
        actual = execute(operation, raw, **config)
        artifact = raw[0, 4:9]
        grid = np.arange(len(artifact), dtype=float)
        # At p=0, the least-squares straight line is the smoothing-spline limit.
        residual = artifact - np.polyval(np.polyfit(grid, artifact, 1), grid)
        corrected = residual - residual[:3].mean() + 1.0
        suffix = raw[0, 9:]
        expected = np.r_[raw[0, :4], corrected, suffix - suffix[:3].mean() + corrected[-3:].mean()]
        np.testing.assert_allclose(actual[0], expected, atol=1e-12)
        assert np.ptp(corrected) > 0
    elif operation == "inter_brain_connectivity":
        rows, config = _dyad_case()
        result = execute(operation, rows, **config)
        a, b = [np.asarray(rows[0][key]) for key in ("a", "b")]
        independent = np.asarray([np.corrcoef(a, np.roll(b, offset, axis=1))[:2, 2:] for offset in range(8)])
        np.testing.assert_allclose(result["inter_brain_matrix"], independent[0], atol=1e-12)
        # The observed draw is included. Compare tails with tolerance for floating-point equality across oracles.
        expected = (np.abs(independent).max(axis=(1, 2))[:, None, None] >= np.abs(independent[0]) - 1e-12).mean(0)
        np.testing.assert_array_equal(result["p_fwer"], expected)
        assert result["permutation_count"] == 8


@pytest.mark.parametrize("operation", _TEMPLATES.values())
def test_resolved_runtime_reference(operation):
    registry = create_default_registry()
    _assert_reference(lambda op, data, **p: registry.execute(op, OperationContext(Backend(), data, p)), operation)


def test_mara_default_spline_and_leading_artifact():
    pytest.importorskip("csaps")
    registry = create_default_registry()
    data = np.array([[4., 8., 6., 7., 2., 2., 2., 2., 2., 9., 7., 9., 8., 2., 2., 2., 2.]])
    mask = [True] * 4 + [False] * 5 + [True] * 4 + [False] * 4
    actual = registry.execute("mara", OperationContext(Backend(), data, {"sfreq": 10., "artifact_mask": mask}))
    # Equal-grid natural spline roughness penalty from the two interior second differences.
    differences = np.diff(np.eye(4), n=2, axis=0) / 0.1
    metric = np.array([[4., 1.], [1., 4.]]) * 0.1
    smoothing_matrix = np.eye(4) + (6 * 0.01 / 0.99) * differences.T @ np.linalg.solve(metric, differences)
    leading = data[0, :4] - np.linalg.solve(smoothing_matrix, data[0, :4])
    interior = data[0, 9:13] - np.linalg.solve(smoothing_matrix, data[0, 9:13])
    leading += 2 - leading[1:].mean()
    interior += 2 - interior[:3].mean()
    expected = np.r_[leading, np.full(5, 2.), interior, np.full(4, interior[1:].mean())]
    np.testing.assert_allclose(actual[0], expected, atol=1e-12)


def test_dyad_joint_shift_exact_and_monte_carlo():
    rows, config = _dyad_case()
    channels = {"channels_a": ["left", "right"], "channels_b": ["left", "right"]}
    rows[0].update(channels)
    rows.append({
        **rows[0], "dyad_id": "pair-02", "participant_a": "sub-3", "participant_b": "sub-4",
        "a": np.roll(rows[0]["b"], 2, axis=1).tolist(), "b": rows[0]["a"],
    })
    registry = create_default_registry()

    def execute(**parameters):
        return registry.execute("inter_brain_connectivity", OperationContext(Backend(), rows, {**config, **parameters}))

    by_dyad = [
        np.asarray([np.corrcoef(row["a"], np.roll(row["b"], shift, axis=1))[:2, 2:] for shift in range(8)])
        for row in rows
    ]
    z = np.arctanh(np.clip(by_dyad, -1 + 1e-12, 1 - 1e-12))
    observed = (z[0, 0] + z[1, 0]) / 2

    def tail(shifts):
        null = np.array([np.abs((z[0, first] + z[1, second]) / 2).max() for first, second in shifts])
        return (null[:, None, None] >= np.abs(observed) - 1e-12).sum(axis=0)

    exact = execute(n_permutations=64)
    np.testing.assert_allclose(exact["inter_brain_matrix"], np.tanh(observed), atol=1e-12)
    np.testing.assert_array_equal(exact["p_fwer"], tail(product(range(8), repeat=2)) / 64)
    rng = np.random.default_rng(53)
    shifts = rng.integers(0, 8, size=(59, 2))
    simulated = execute(n_permutations=59, random_state=53, exact=False)
    np.testing.assert_array_equal(simulated["p_fwer"], (tail(shifts) + 1) / 60)
    rows[1]["channels_b"] = ["right", "left"]
    with pytest.raises(ValueError, match="same ordered channels"):
        execute(n_permutations=64)


@pytest.mark.parametrize("operation", _TEMPLATES.values())
def test_resolved_runtime_rejects(operation):
    registry = create_default_registry()
    if operation == "mixed_anova":
        rows, p = _mixed_case()
        rows.append(rows[0].copy())
        expected = "contribute once"
    elif operation == "wtc":
        rows, p = _wtc_case()
        p["band_hz"] = [0.016, 0.023]
        expected = "cone of influence"
    elif operation == "mara":
        rows, p = _mara_case()
        p["artifact_mask"] = [True] * rows.shape[1]
        expected = "clean anchors"
    else:
        rows, p = _dyad_case()
        rows[0].update({"channels_a": ["left", "right"], "channels_b": ["left", "right"]})
        rows.append({**rows[0], "dyad_id": "pair-02", "participant_a": "sub-3"})
        expected = "disjoint participants"
    with pytest.raises(ValueError, match=expected):
        registry.execute(operation, OperationContext(Backend(), rows, p))


@pytest.mark.parametrize("template_id", _TEMPLATES)
def test_resolved_template_execution(template_id, tmp_path: Path, monkeypatch):
    probe = CompiledProbe(template_id, (create_method_atom_library(), create_default_registry()), tmp_path, monkeypatch)
    _assert_reference(
        lambda op, data, **p: probe.execute(op, OperationContext(Backend(), data, p)), _TEMPLATES[template_id]
    )
