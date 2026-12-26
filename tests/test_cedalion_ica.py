"""Reject unstable ICA outputs even when every entry is finite."""

import numpy as np
import pytest

from fnirs_flow.adapters.cedalion_contracts import _decompose


@pytest.mark.parametrize("scale", [1e-12, 1.0, 1e12])
def test_ica_round_trip_is_relative_to_signal_scale(scale):
    signal = np.array([[1, 0.1, 0.2, 0], [0.4, 0.7, 0.8, 1]]) * scale
    weights = np.array([[1.0, 1.0], [1.0, -1.0]])
    result = _decompose("ica_decomposition", lambda data: weights, signal)
    np.testing.assert_allclose(result["independent_components"][0], signal.sum(axis=0))
    bad = np.array([[1.0, 1.0], [1.0, 1.0 + 1e-13]])
    assert np.linalg.matrix_rank(bad) == 2
    with pytest.raises(ValueError, match="unstable"):
        _decompose("ica_decomposition", lambda data: bad, signal)


@pytest.mark.parametrize("weights", [np.ones((2, 2)), np.full((2, 2), np.nan), np.eye(3)])
def test_ica_requires_invertible_channel_weights(weights):
    with pytest.raises(ValueError, match="weights|rank-deficient"):
        _decompose("ica_decomposition", lambda data: weights, np.eye(2))


def test_ica_rejects_empty_data_before_invoking_the_backend():
    with pytest.raises(ValueError, match="nonempty"):
        _decompose("ica_decomposition", None, np.empty((2, 0)))


def test_ica_rejects_bad_inverse_even_if_channel_weights_are_valid(monkeypatch):
    monkeypatch.setattr(np.linalg, "inv", lambda values: np.full_like(values, np.inf))
    with pytest.raises(ValueError, match="nonfinite mixing matrix"):
        _decompose("ica_decomposition", lambda data: np.eye(2), np.eye(2))
