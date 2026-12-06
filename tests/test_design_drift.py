"""Low-order polynomial drift regressors in processed-Hb design models."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from fnirs_flow.analysis.design_models import (
    compile_condition_glm,
    compile_event_order_glm,
    compile_post_event_fir,
    drift_columns,
)


@dataclass(frozen=True)
class _Event:
    onset: float
    duration: float
    trial_type: str
    event_eligible: bool = True
    duplicate_of_window: str = ""
    event_number: str = ""


def _events(count: int = 5, spacing: float = 60.0, duration: float = 30.0, start: float = 120.0):
    return [
        _Event(
            onset=start + i * spacing,
            duration=duration,
            trial_type=f"manipulation_{i + 1}",
            event_number=str(i + 1),
        )
        for i in range(count)
    ]


def _axis(total_s: float = 900.0, hz: float = 1.0):
    return np.arange(0.0, total_s, 1.0 / hz)


def test_drift_order_zero_preserves_historical_design():
    t = _axis()
    events = _events()
    baseline = compile_condition_glm(t, events)
    with_zero = compile_condition_glm(t, events, drift_order=0)
    assert baseline.regressor_names == with_zero.regressor_names
    assert np.array_equal(baseline.matrix, with_zero.matrix)
    assert baseline.design_hash == with_zero.design_hash


@pytest.mark.parametrize("order", [1, 2, 3])
def test_drift_columns_are_added_and_ordered(order):
    t = _axis()
    bundle = compile_condition_glm(t, _events(), drift_order=order)
    names = list(bundle.regressor_names)
    assert names[-order - 1 : -1] == [f"drift_{p}" for p in range(1, order + 1)]
    assert names[-1] == "constant"
    assert bundle.rank == bundle.matrix.shape[1]
    assert np.isfinite(bundle.condition_number)


def test_drift_columns_require_increasing_axis():
    with pytest.raises(ValueError):
        drift_columns(np.array([1.0, 0.5, 0.0]), 1)
    with pytest.raises(ValueError):
        drift_columns(np.arange(0.0, 10.0), -1)
    with pytest.raises(ValueError):
        drift_columns(np.arange(0.0, 10.0), 11)


def test_drift_order_recovers_event_amplitude_under_quadratic_drift():
    t = _axis(total_s=900.0)
    events = _events()
    design0 = compile_condition_glm(t, events, drift_order=0)
    design2 = compile_condition_glm(t, events, drift_order=2)
    u = (t - t.mean()) / (t[-1] - t[0])
    drift = 4.0 * u**2 - 2.0 * u

    truth = 0.8
    response = design0.matrix[:, 0] * truth
    signal = response + drift

    def beta(bundle):
        return float(np.linalg.lstsq(bundle.matrix, signal, rcond=None)[0][0])

    assert abs(beta(design0) - truth) > 0.05
    assert abs(beta(design2) - truth) < 0.02


def test_all_models_accept_drift_order():
    t = _axis()
    events = _events()
    for compile_model in (compile_condition_glm, compile_post_event_fir, compile_event_order_glm):
        bundle = compile_model(t, events, drift_order=2)
        assert any(name.startswith("drift_") for name in bundle.regressor_names)
