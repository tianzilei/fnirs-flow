"""Never train or resample under a seed different from the one in the receipt."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.acquisition.reference_data import resolve_nirsspm_reference_dir
from fnirs_flow.dependencies.models import EnvironmentActionType, RequirementStatus
from fnirs_flow.dependencies.resolver import DependencyResolver
from fnirs_flow.execution import deep_learning_handlers as dl
from fnirs_flow.execution import scientific_inference as inf
from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.variational_encoder import fit_variational_encoder
from tests.test_dependency_evidence import req


def classify(**options):
    inputs = dict(X=np.arange(32).reshape(4, 8), y=[0, 0, 1, 1], **options)
    return dl._execute("cnn_classification", OperationContext(None, None, inputs))


@pytest.mark.parametrize("value", [True, 0.75, "1", -1, 2**32])
def test_seed_rejected_before_model_or_permutation(monkeypatch, value):
    monkeypatch.setitem(sys.modules, "torch", None)
    with pytest.raises(ValueError, match="random_state"):
        classify(random_state=value)
    with pytest.raises(ValueError, match="random_state"):
        inf.permutation_mean_difference([[1, 2], [2, 3]], design="paired", n_permutations=10, random_state=value)


def test_valid_seed_remains_an_integer_even_without_optional_torch(monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    with pytest.raises(ImportError, match="deep-learning"):
        classify(random_state=2**32 - 1)
    result = inf.permutation_mean_difference(
        [[1, 2], [2, 3]], design="paired", n_permutations=10, random_state=np.int64(5)
    )
    assert type(result["random_state"]) is int and result["random_state"] == 5


@pytest.mark.parametrize("value", [True, "1", 1e-100, 1e100, 1 << 2000])
def test_unrepresentable_optimizer_settings_do_not_start_training(value, monkeypatch):
    monkeypatch.setitem(sys.modules, "torch", None)
    with pytest.raises(ValueError, match="learning_rate"):
        classify(learning_rate=value)
    with pytest.raises(ValueError, match="beta"):
        fit_variational_encoder(np.arange(32).reshape(4, 1, 8), None, dict(beta=value))


def test_optional_capability_check_is_not_an_install_request(tmp_path):
    resolution = req(RequirementStatus.CAPABILITY_MISSING)
    profile = SimpleNamespace(profile_id="p", environment_strategy="local")
    action = DependencyResolver()._create_environment_action(resolution.package, profile, resolution)
    assert action.action_type == EnvironmentActionType.CHECK_CAPABILITY and action.package == resolution.package
    missing = tmp_path / "unknown"
    assert resolve_nirsspm_reference_dir(missing) == missing


def test_bootstrap_seed_limits_and_replay():
    x = [2.0, -1.0, 4.0, 7.0]
    a = inf.bootstrap_mean_ci(x, n_boot=33, random_state=2**32 - 1)
    assert a == inf.bootstrap_mean_ci(x, n_boot=33, random_state=np.uint32(2**32 - 1))
    with pytest.raises(ValueError, match="random_state"):
        inf.bootstrap_mean_ci(x, n_boot=33, random_state=True)
    assert inf.positive_float32_parameter(1e-3, name="learning_rate") == 1e-3
