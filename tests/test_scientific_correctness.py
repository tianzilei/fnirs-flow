"""Correctness regressions for scientific MethodAtom handlers."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.result_outputs import ROIResult, compute_group_statistics
from fnirs_flow.execution.scientific_handlers import _execute


def _context(raw, **parameters) -> OperationContext:
    return OperationContext(adapter=None, raw=raw, parameters=parameters)


def test_pca_denoising_reconstructs_observation_space():
    rng = np.random.default_rng(0)
    data = rng.normal(size=(6, 60))

    restored = _execute("pca_denoising", _context(data, n_components=6))

    assert isinstance(restored, np.ndarray)
    assert restored.shape == data.shape
    assert np.isfinite(restored).all()


def test_ica_denoising_reconstructs_observation_space():
    import warnings

    from sklearn.exceptions import ConvergenceWarning

    rng = np.random.default_rng(0)
    data = rng.normal(size=(6, 200))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        restored = _execute("ica_denoising", _context(data, n_components=6))

    assert isinstance(restored, np.ndarray)
    assert restored.shape == data.shape
    assert np.isfinite(restored).all()


def test_pca_subset_components_preserve_channel_axis():
    data = np.arange(6 * 40, dtype=float).reshape(6, 40)

    restored = _execute("pca_denoising", _context(data, n_components=2))

    assert restored.shape == data.shape


def test_rls_requires_reference_with_matching_length():
    data = np.ones((2, 10))
    reference = np.ones(4)

    with pytest.raises(ValueError, match="match the signal length"):
        _execute("rls", _context(data, reference=reference))


def test_rls_correction_is_finite_for_matching_reference():
    rng = np.random.default_rng(1)
    data = rng.normal(size=(2, 50))
    reference = rng.normal(size=50)

    corrected = _execute("rls", _context(data, reference=reference))

    assert corrected.shape == data.shape
    assert np.isfinite(corrected).all()


def test_eta_squared_uses_group_means():
    result = _execute("eta_squared", _context(None, groups=[[1, 2, 3], [4, 5, 6]]))

    assert result["eta_squared"] == pytest.approx(13.5 / 17.5)


def test_eta_squared_rejects_missing_groups():
    with pytest.raises(ValueError, match="requires groups"):
        _execute("eta_squared", _context([1.0, 2.0]))


def test_bayes_factor_depends_on_the_data():
    null_like = _execute("bayes_factor", _context(np.array([-1.0, 1.0, -1.0, 1.0])))
    shifted = _execute("bayes_factor", _context(np.array([5.0, 5.5, 6.0, 6.5])))

    assert null_like["bf10"] == pytest.approx(0.5)
    assert shifted["bf10"] > 1.0


def test_bootstrap_interval_has_width():
    data = np.arange(10, dtype=float)

    result = _execute("bootstrap_confidence_interval", _context(data, n_boot=200, random_state=0))

    lower, upper = result["ci"]
    assert lower < upper
    assert lower <= result["estimate"] <= upper


def test_power_analysis_fails_instead_of_returning_a_fake_interval():
    with pytest.raises(NotImplementedError, match="power_analysis"):
        _execute("power_analysis", _context(np.arange(10, dtype=float)))


def test_group_summary_does_not_treat_zero_variance_as_significant():
    results = [
        ROIResult(subject=f"sub-{index}", roi="ROI-1", chromophore="hbo", contrast="A", beta=0.5, t_stat=1.0)
        for index in range(3)
    ]

    summaries = compute_group_statistics(results)

    assert len(summaries) == 1
    summary = summaries[0]
    assert summary.p_value == 1.0
    assert summary.confidence_interval == (0.5, 0.5)
