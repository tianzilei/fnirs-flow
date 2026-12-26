import numpy as np
import pytest

from fnirs_flow.execution import deep_learning_handlers as dl
from fnirs_flow.execution.operation_contracts import OperationContext


def run(op="cnn", **params):
    base = dict(X=[[0.0, 1.0], [1.0, 2.0], [3.0, 4.0], [5.0, 6.0]], y=[0, 0, 1, 1], groups=list("abcd"))
    return dl._execute(op, OperationContext(None, None, {**base, **params}))


def test_tensor_and_label_contracts_before_training():
    for array, op in [([[1, 2]], "2d_cnn_classification"), ([1, 2], "cnn"), ([[1.0e100, 2.0]], "cnn")]:
        with pytest.raises(ValueError, match="finite"):
            dl._features(array, op)
    assert dl._features([[1, 2]], "cnn").shape == (1, 1, 2)
    for labels in [[1], ["", "a"], [0, np.nan], [1, "None"], ["x", " y"]]:
        with pytest.raises(ValueError):
            dl._labels(labels, 2)
    for op, changes in [
        ("vae_representation", dict(test_groups=["missing"])),
        ("cnn", dict(y=[0] * 4)),
        ("cnn", dict(learning_rate=-1)),
    ]:
        with pytest.raises(ValueError):
            run(op, **changes)


@pytest.mark.parametrize("operation", ["cnn", "transfer_learning"])
def test_holdout_cannot_invent_new_classes_or_reuse_signed_zero_rows(operation):
    holdout = dict(X_test=[[8.0, 9.0], [7.0, 8.0]], test_groups=["e", "f"], y_test=[1, 2])
    with pytest.raises(ValueError, match="classes"):
        run(operation, **holdout)
    holdout.update(X_test=[[-0.0, 1.0], [7.0, 8.0]], y_test=[1, 0])
    with pytest.raises(ValueError, match="identical"):
        run(operation, **holdout)
    holdout.update(X_test=[[2.0], [3.0]])
    with pytest.raises(ValueError, match="dimensions"):
        run(operation, **holdout)


def test_classifier_construction_and_nonfinite_network_rejection(monkeypatch):
    torch = pytest.importorskip("torch")

    def architecture(op, **p):
        return dl._classifier(op, torch, torch.nn, 3, 4, 2, 2, 8, p)

    for name, params, code in [
        ("unknown", {}, "No verified"),
        ("cnn_lstm_hybrid_classification", dict(cnn_kernel=2), "odd"),
        ("transformer", {}, "divide"),
    ]:
        with pytest.raises(ValueError, match=code):
            architecture(name, **params)
    result = run(hidden_size=4)
    assert result["prediction_scope"] == "training"
    np.testing.assert_allclose(result["probabilities"].sum(axis=1), 1.0, atol=1.0e-6)

    class Invalid(torch.nn.Module):
        def __init__(self, only_inference):
            super().__init__()
            self.weight = torch.nn.Parameter(torch.tensor(0.0))
            self.only_inference = only_inference

        def forward(self, x):
            multiplier = 1.0 if self.training and self.only_inference else float("nan")
            return self.weight * torch.ones((len(x), 2)) * multiplier

    for evaluation in (False, True):
        monkeypatch.setattr(dl, "_classifier", lambda *args, evaluation=evaluation: Invalid(evaluation))
        with pytest.raises(ValueError, match="finite"):
            run()
