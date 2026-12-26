"""Unit and cohort identities at the ComBat boundary."""

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.analysis.numerics import lag_one_correlation
from fnirs_flow.execution import batch_harmonization as model


@pytest.mark.parametrize("factor", [1e-250, 1e250, 1.0])
def test_lag_is_dimensionless(factor):
    values = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    assert lag_one_correlation(values * factor) == pytest.approx(1.0)
    assert lag_one_correlation(values * factor + factor * 2**48) == pytest.approx(1.0, abs=0.002)
    assert lag_one_correlation(values[:2]) is None
    assert lag_one_correlation(values * 0) is None
    with pytest.raises(ValueError):
        lag_one_correlation(np.array([1, 2, np.nan]))


def cohort():
    data = np.random.default_rng(59).normal(size=(12, 5))
    rows = [
        dict(participant_id=f"p{i}", site="A" if i < 6 else "B", sex=str(i % 2), age=1e13 + i * 2) for i in range(12)
    ]
    return dict(
        observations=data,
        metadata=rows,
        subject_ids=[r["participant_id"] for r in rows],
        fit_scope="descriptive_cohort",
        continuous_covariates=["age"],
        categorical_covariates=["sex"],
    )


def backend(monkeypatch, fn):
    monkeypatch.setitem(sys.modules, "neuroCombat", SimpleNamespace(neuroCombat=fn))
    monkeypatch.setattr(model, "version", lambda name: "test")


def test_preserve_units_and_alignment(monkeypatch):
    args = cohort()
    x = args.pop("observations") * np.array([1e-220, 1e220, 1.0, 0.1, 3])
    ids = args.pop("subject_ids")
    rows = args.pop("metadata")
    for i, row in enumerate(rows):
        row["site"] = int(i >= 6)

    def check(dat, covars, **kwargs):
        assert list(covars["site"]) == ["0"] * 6 + ["1"] * 6
        assert np.unique(covars["age"].to_numpy().astype("float32")).size == 12
        assert np.all((np.std(dat, axis=1) > 0.01) & (np.std(dat, axis=1) < 2))
        return {"data": dat}

    backend(monkeypatch, check)
    result = model.harmonize_cohort(dict(feature_matrix=x, subject_ids=ids), dict(rows=rows[::-1]), rows, **args)
    np.testing.assert_allclose(result["harmonized_data"], x, rtol=1e-13, atol=0)
    assert result["subject_ids"] == ids


def test_real_combat_is_invariant_under_units():
    pytest.importorskip("neuroCombat")
    args = cohort()
    samples = args["observations"]
    powers = np.array([200, -200, 0, 500, -500])
    first = model.harmonize_cohort(**args)["harmonized_data"]
    args["observations"] = np.ldexp(samples, powers)
    for i, row in enumerate(args["metadata"]):
        row["age"] = i
    second = model.harmonize_cohort(**args)["harmonized_data"]
    np.testing.assert_allclose(np.ldexp(second, -powers), first, rtol=1e-9, atol=1e-12)


@pytest.mark.parametrize(
    "bad",
    [
        dict(metadata=None),
        dict(metadata=[{}]),
        dict(metadata=[1]),
        dict(fit_scope="predict"),
        dict(ref_batch="absent"),
        dict(eb=1),
        dict(observations=np.zeros((12, 1))),
        dict(continuous_covariates="age"),
        dict(continuous_covariates=["age", "sex"]),
        dict(categorical_covariates=["site"]),
        dict(categorical_covariates=["missing"]),
        dict(subject_ids=["p0"] * 12),
        dict(observations=np.ones((12, 5))),
        dict(covariates=[dict(participant_id="different")]),
    ],
)
def test_invalid_request(bad):
    with pytest.raises(ValueError):
        model.harmonize_cohort(**{**cohort(), **bad})


@pytest.mark.parametrize(
    "column,value",
    [
        ("site", np.nan),
        ("site", None),
        ("sex", np.inf),
        ("age", "inf"),
        ("age", None),
        ("age", 1e49),
        ("participant_id", ""),
        ("participant_id", None),
        ("participant_id", "p0"),
    ],
)
def test_invalid_metadata(column, value):
    args = cohort()
    args["metadata"][-1][column] = value
    with pytest.raises(ValueError):
        model.harmonize_cohort(**args)


@pytest.mark.parametrize("column", ["sex", "age"])
def test_constant_or_confounded(column):
    args = cohort()
    for row in args["metadata"]:
        row[column] = 1 if column == "sex" else int(row["site"] == "B")
    with pytest.raises(ValueError):
        model.harmonize_cohort(**args)


def test_unavailable_and_unsupported(monkeypatch):
    monkeypatch.setitem(sys.modules, "neuroCombat", None)
    with pytest.raises(ImportError, match="harmonization"):
        model.harmonize_cohort(**cohort())
    backend(monkeypatch, None)
    with pytest.raises(ValueError, match="unanchored"):
        model.harmonize_cohort(**cohort(), ref_batch="A")


@pytest.mark.parametrize("data", [np.zeros((2, 12)), np.full((5, 12), np.nan)])
def test_result_shape_and_finiteness(monkeypatch, data):
    backend(monkeypatch, lambda **kwargs: dict(data=data))
    with pytest.raises(ValueError):
        model.harmonize_cohort(**cohort())
