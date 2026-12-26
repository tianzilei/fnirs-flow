"""Cross-check binary64 contrast estimates against independently read tables."""

import json

import numpy as np
import pytest

from fnirs_flow.analysis.contrasts import estimate_contrast
from fnirs_flow.execution import processed_hb_acceptance as acceptance


def tables():
    base = dict(calculation_status="success", model_id="m", fnirs_record_id="r")
    names = ["a", "b", "c"]
    beta = [dict(base, regressor=k, beta=str(v)) for k, v in zip(names, [1e16, 1, -1e16], strict=True)]
    cov = [
        dict(base, regressor_i=a, regressor_j=b, covariance=str(1e-15 if a == b else 0)) for a in names for b in names
    ]
    contrasts = [dict(base, contrast_id="x", estimate="1", weights_json="[1,1,1]", covariance_json="[[3e-15]]")]
    designs = [dict(base, regressor_names_json=json.dumps(names))]
    return beta, cov, contrasts, designs


def test_small_contrast_between_large_terms():
    fit = dict(beta=[1e16, 1.0, -1e16], covariance=np.eye(3) * 1e-15, df=30)
    result = estimate_contrast(fit, np.ones(3))
    assert result["estimate"] == 1.0
    assert result["statistic"] == pytest.approx(1 / np.sqrt(3e-15))
    assert acceptance._reconstruct_contrasts(*tables()) == dict(checked=1, failures=[], passed=True)


def test_products_round_only_after_cancellation():
    a = 1 + 2**-27
    b = 1 - 2**-27
    result = estimate_contrast(dict(beta=[a, 1], covariance=np.eye(2), df=12), np.array([b, -1]))
    assert result["estimate"] == -(2**-54)
    fit = dict(beta=[1e308, 1e308, 3.0], covariance=np.eye(3), df=12)
    assert estimate_contrast(fit, np.array([2.0, -2.0, 1.0]))["estimate"] == 3.0


def test_small_values_are_not_interchangeable_with_zero():
    beta, cov, contrasts, designs = tables()
    contrasts[0].update(estimate="0", weights_json="[0,1,0]", covariance_json="[[1e-15]]")
    beta[1]["beta"] = "1e-13"
    assert not acceptance._reconstruct_contrasts(beta, cov, contrasts, designs)["passed"]
    contrasts[0]["estimate"] = "1e-13"
    assert acceptance._reconstruct_contrasts(beta, cov, contrasts, designs)["passed"]


@pytest.mark.parametrize(
    "change",
    [
        dict(covariance_json="[]"),
        dict(covariance_json="[[0]]"),
        dict(covariance_json="[[5e-15]]"),
        dict(covariance_json="[[3e-15,0]]"),
        dict(contrast_dimension="2"),
        dict(weights_json="[true,1,1]"),
        dict(weights_json="[1,1,1e999]"),
        dict(weights_json="[0,0,0]"),
        dict(model_id="no"),
        dict(calculation_status="fail"),
        dict(estimate="nan"),
        dict(estimate="0"),
    ],
)
def test_bad_contrasts_fail_acceptance(change):
    beta, cov, contrasts, designs = tables()
    contrasts[0].update(change)
    assert not acceptance._reconstruct_contrasts(beta, cov, contrasts, designs)["passed"]


@pytest.mark.parametrize("i", [0, 1, 2])
def test_duplicate_success_rows(i):
    data = tables()
    data[i].append(data[i][0])
    assert not acceptance._reconstruct_contrasts(*data)["passed"]


@pytest.mark.parametrize("i", [0, 1, 3])
def test_missing_rows_are_reported(i):
    data = tables()
    data[i].pop()
    assert not acceptance._reconstruct_contrasts(*data)["passed"]


def test_nonfinite_source_and_ambiguous_columns(tmp_path):
    beta, cov, contrasts, designs = tables()
    beta[0]["beta"] = "inf"
    assert not acceptance._reconstruct_contrasts(beta, cov, contrasts, designs)["passed"]
    designs[0]["regressor_names_json"] = '["a","b","b"]'
    assert not acceptance._reconstruct_contrasts(beta, cov, contrasts, designs)["passed"]
    path = tmp_path / "data.csv"
    path.write_text("regressor,beta,beta\na,0,1\n")
    with pytest.raises(ValueError):
        acceptance._csv_rows(path)


def test_freeze_history_and_tampering(tmp_path):
    assert not acceptance._verify_feature_freeze(tmp_path)[0]
    for n, text in enumerate(("{", "null", "{}")):
        (tmp_path / f"feature_freeze_manifest_{n}.json").write_text(text)
    assert not acceptance._verify_feature_freeze(tmp_path)[0]
    manifest = dict(config_sha256="cfg", input_manifest_sha256="inputs", mapping_sha256="mapping", artifact_sha256={})
    for field, name in [("feature", "features"), ("qc", "qc")]:
        path = tmp_path / f"channel_window_{name}.csv.gz"
        path.write_bytes(name.encode())
        digest = acceptance.sha256_file(path)
        manifest[field + "_table_sha256"] = digest
        manifest["artifact_sha256"][path.name] = digest
    (tmp_path / "feature_freeze_manifest_4.json").write_text(json.dumps(manifest))
    assert acceptance._verify_feature_freeze(tmp_path) == (True, [])
    path.write_bytes(b"changed")
    assert not acceptance._verify_feature_freeze(tmp_path)[0]
