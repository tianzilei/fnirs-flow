"""Fail-closed contract for scientific operations without correct implementations."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.operations import create_default_registry
from fnirs_flow.execution.scientific_handlers import (
    SCIENTIFIC_OPERATIONS,
    UNIMPLEMENTED_SCIENTIFIC_OPERATIONS,
    _execute,
)

UNIMPLEMENTED_OPERATIONS = sorted(UNIMPLEMENTED_SCIENTIFIC_OPERATIONS)


def _context(raw=None, **parameters):
    return OperationContext(adapter=None, raw=raw, parameters=parameters)


@pytest.mark.parametrize("operation", UNIMPLEMENTED_OPERATIONS)
def test_unimplemented_operation_raises_not_implemented(operation):
    with pytest.raises(NotImplementedError, match=operation):
        _execute(operation, _context(np.arange(20.0)))


@pytest.mark.parametrize("operation", UNIMPLEMENTED_OPERATIONS)
def test_unimplemented_operation_is_not_an_executable_catalog_entry(operation):
    assert operation not in SCIENTIFIC_OPERATIONS


@pytest.mark.parametrize("operation", UNIMPLEMENTED_OPERATIONS)
def test_unimplemented_operation_has_no_executable_handler(operation):
    registry = create_default_registry()
    spec = registry.get(operation)
    assert spec is not None
    assert spec.handler_factory_for("mne_nirs") is None
    errors = registry.validate_execution(
        operation,
        scope=spec.execution_scope or "run",
        require_handler=True,
    )
    assert any("no registered handler" in error for error in errors), errors


def test_alff_falff_no_longer_silently_detrends():
    data = np.vstack([np.arange(10.0), np.arange(10.0)[::-1]])

    with pytest.raises(NotImplementedError, match="ALFF"):
        _execute("alff_falff", _context(data))


def test_block_average_points_at_the_real_block_averaging_operation():
    with pytest.raises(NotImplementedError, match="block_averaging"):
        _execute("block_average", _context(np.ones((2, 8))))


def test_artifact_detection_no_longer_returns_the_input_unchanged():
    data = np.ones((2, 8))

    with pytest.raises(NotImplementedError, match="Artifact detection"):
        _execute("artifact_detection", _context(data))


def test_anova_family_no_longer_fits_a_one_way_model():
    values = np.arange(12.0)
    for operation in ("repeated_measures_anova", "mixed_anova", "two_way_anova"):
        with pytest.raises(NotImplementedError, match=operation):
            _execute(operation, _context(values, groups=[[0, 1, 2], [3, 4, 5]]))


def test_cluster_tests_no_longer_run_a_global_permutation():
    for operation in ("cluster_permutation_test", "spatiotemporal_cluster_test"):
        with pytest.raises(NotImplementedError, match=operation):
            _execute(operation, _context(groups=[[1.0, 2.0, 3.0], [2.0, 3.0, 4.0]]))


def test_games_howell_no_longer_runs_tukey():
    values = np.arange(9.0)
    groups = np.repeat(["a", "b", "c"], 3)

    with pytest.raises(NotImplementedError, match="Games-Howell"):
        _execute("post_hoc_games_howell", _context(values=values, groups=groups))


def test_mara_does_not_masquerade_as_spline_correction():
    with pytest.raises(NotImplementedError, match="MARA"):
        _execute("mara", _context(np.ones((2, 16))))


def test_supported_neighbour_operations_remain_implemented():
    assert _execute("detrending", _context(np.vstack([np.arange(10.0), np.arange(10.0)]))).shape == (2, 10)

    comparison = _execute(
        "group_comparison",
        _context(groups=[[1.0, 2.0, 3.0], [2.0, 3.0, 4.0]]),
    )
    assert np.isfinite(comparison["p_value"]).all()

    permutation = _execute(
        "permutation_test",
        _context(groups=[[1.0, 2.0, 3.0], [2.0, 3.0, 4.0]], n_permutations=50),
    )
    assert 0.0 < permutation["p_value"] <= 1.0

    anova = _execute(
        "one_way_anova",
        _context(np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), groups=[0, 0, 1, 1, 2, 2]),
    )
    assert "statistic" in anova

    tukey = _execute(
        "post_hoc_tukey",
        _context(values=np.arange(9.0), groups=np.repeat(["a", "b", "c"], 3)),
    )
    assert tukey["method"] == "tukey_hsd"
