"""AR(1) noise-model regressions for the MNE first-level GLM."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from fnirs_flow.adapters.mne_nirs_analysis import first_level_glm


def _ar1_noise(size: int, rho: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = np.zeros(size)
    for index in range(1, size):
        noise[index] = rho * noise[index - 1] + rng.normal()
    return noise


def _design(size: int) -> dict[str, object]:
    time = np.arange(size)
    x = np.column_stack([np.ones(size), np.sin(2 * np.pi * time / 40.0)])
    return {
        "design_matrix": x,
        "conditions": ["task"],
        "regressor_names": ["constant", "task"],
    }


def test_ar1_is_estimated_and_reduces_inflated_significance():
    size = 400
    design = _design(size)
    task = design["design_matrix"][:, 1]  # type: ignore[index]
    data = 1e-6 * (task + _ar1_noise(size, rho=0.8))
    raw = SimpleNamespace(get_data=lambda: data[None, :])

    ols = first_level_glm(raw, design, noise_model="ols")
    ar1 = first_level_glm(raw, design, noise_model="ar1")

    assert ar1["noise_model"] == "ar1"
    assert len(ar1["ar1_rho"]) == 1
    assert abs(ar1["ar1_rho"][0]) > 0.5
    assert abs(float(ar1["t_stats"][0, 1])) < abs(float(ols["t_stats"][0, 1]))


def test_unknown_noise_model_fails_closed():
    raw = SimpleNamespace(get_data=lambda: np.ones((1, 40)))

    try:
        first_level_glm(raw, _design(40), noise_model="ar1_irls")
    except ValueError as exc:
        assert "noise_model" in str(exc)
    else:  # pragma: no cover - assertion helper
        raise AssertionError("unknown noise model was accepted")
