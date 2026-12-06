"""Full empirical-Bayes ComBat path when the optional dependency is installed."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.operations import create_default_registry


def test_neurocombat_path_is_used_when_dependency_is_available():
    pytest.importorskip("neuroCombat")
    pandas = pytest.importorskip("pandas")  # noqa: F841

    rng = np.random.default_rng(5)
    batch = ["site_a", "site_a", "site_b", "site_b", "site_c", "site_c"]
    age = [20.0, 30.0, 25.0, 35.0, 40.0, 50.0]
    data = rng.normal(size=(3, 6))
    data[:, :2] += 2.0
    data[:, 2:4] -= 1.0
    data[:, 4:] += 0.5

    adjusted = create_default_registry().execute(
        "combat_harmonization",
        OperationContext(
            adapter=None,
            raw=data,
            parameters={
                "batch": batch,
                "covariates": {"age": age},
                "continuous_covariates": ["age"],
            },
        ),
    )

    assert isinstance(adjusted, np.ndarray)
    assert adjusted.shape == data.shape
    assert np.isfinite(adjusted).all()
    assert not np.allclose(adjusted, data)
    assert np.allclose(adjusted.mean(), data.mean(), rtol=0.05, atol=0.05)
