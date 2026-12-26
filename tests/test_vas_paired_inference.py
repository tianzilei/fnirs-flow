"""Paired evaluation, missing targets and reproducible VAS audit artifacts."""

import json

import numpy as np
import pytest

from fnirs_flow.processed_hb import vas as module


def inputs():
    rng = np.random.default_rng(33)
    return dict(
        subject_ids=list("abcdef"),
        record_ids=list("ABCDEF"),
        window_ids=["pre", "middle", "post"],
        static_features=rng.normal(size=(6, 1)),
        physiology_features=rng.normal(size=(6, 3, 1)),
        static_feature_schema=["age"],
        physiology_feature_schema=["hbo"],
        vas=rng.uniform(1, 9, (6, 3)),
        target_mask=np.ones((6, 3), bool),
        inner_folds=2,
        evaluation_mask_schema={"sources": ["frozen_population"]},
        n_bootstrap=5,
        n_permutations=7,
        allow_reduced_resampling_for_testing=True,
    )


def test_paired_deltas_do_not_lose_small_difference():
    a = np.array([[1e16, 1e16]])
    b = np.array([[1e16, 1e16 + 2]])
    args = (a, b, np.array(["s"]), np.ones_like(a, bool))
    rng = np.random.default_rng(12)
    assert module._permutation_delta(*args, n_permutations=10, rng=rng) == dict(
        observed_delta_mae=-1.0, p_value=1.0, n=10
    )
    assert module._cluster_bootstrap(*args, n_bootstrap=8, rng=rng) == dict(ci_low=-1.0, ci_high=-1.0, n=8)


def test_equal_subject_weighting_and_resampling_exclude_empty_clusters():
    a = np.array([[1.0, 3.0], [5.0, 7.0], [0.0, 0.0], [100.0, 100.0]])
    b = np.zeros_like(a)
    mask = np.ones_like(a, bool)
    mask[-1] = False
    sub = np.array(["s", "s", "t", "u"])
    p = module._permutation_delta(a, b, sub, mask, n_permutations=21, rng=np.random.default_rng(1))
    assert p["observed_delta_mae"] == 2 and p["p_value"] == 1.0
    score = module._cluster_bootstrap(a, b, sub, mask, n_bootstrap=17, rng=np.random.default_rng(2))
    draws = np.random.default_rng(2).choice([4.0, 0.0], size=(17, 2)).mean(axis=1)
    np.testing.assert_allclose([score["ci_low"], score["ci_high"]], np.quantile(draws, [0.025, 0.975]))
    assert score["n"] == 17


@pytest.mark.parametrize("invalid", ["missing", "disjoint", "mismatch"])
def test_resampling_does_not_silently_drop_evaluation_rows(invalid):
    a = np.ones((2, 2))
    b = a.copy()
    mask = np.full_like(a, invalid != "missing", dtype=bool)
    if invalid == "disjoint":
        b[1, 1] = np.nan
    if invalid == "mismatch":
        b = b[:1]
    with pytest.raises(ValueError):
        module._cluster_bootstrap(a, b, np.array(["a", "b"]), mask, n_bootstrap=3, rng=np.random.default_rng(2))


@pytest.mark.parametrize(
    "change,reason",
    [
        (dict(target_mask=np.full((6, 3), "False")), "binary"),
        (dict(target_mask=np.full((6, 3), np.nan)), "binary"),
        (dict(target_mask=np.full((6, 3), 2)), "binary"),
        (dict(target_mask=np.ones(3)), "target_mask"),
        (dict(vas=np.full((6, 3), 11)), "RANGE"),
        (dict(vas_min=10), "RANGE"),
        (dict(vas_max=np.inf), "RANGE"),
        (dict(record_ids=["r"] * 6), "RECORD_ID"),
        (dict(record_ids=[""] * 6), "empty"),
        (dict(record_ids=[None] * 6), "identifier"),
        (dict(window_ids=["a", "b", None]), "WINDOW_ID"),
        (dict(minimum_gain_mae=np.nan), "MINIMUM_GAIN"),
        (dict(minimum_gain_mae=-1), "MINIMUM_GAIN"),
        (dict(gain_alpha=1.0), "GAIN_ALPHA"),
        (dict(n_permutations=True), "RESAMPLE"),
        (dict(n_bootstrap=1.2), "RESAMPLE"),
        (dict(n_permutations=0), "RESAMPLE"),
        (dict(allow_reduced_resampling_for_testing=False), "MINIMUM"),
        (dict(target_mask=np.zeros((6, 3))), "paired"),
        (dict(static_features=np.zeros((4, 2))), "FEATURE_SHAPE"),
        (dict(physiology_features=np.zeros((6, 2, 3))), "FEATURE_SHAPE"),
        (dict(static_features=np.zeros((6, 1)), physiology_features=np.ones((6, 1))), "DUPLICATE"),
        (dict(vas=np.ones(6), target_mask=np.ones(6)), "VAS_SHAPE"),
    ],
)
def test_invalid_settings_are_rejected_before_fitting(change, reason):
    with pytest.raises(ValueError, match=reason):
        module.run_continuous_vas_models(**{**inputs(), **change})


@pytest.mark.parametrize(
    "change,reason",
    [
        (dict(record_ids=None), "RECORD_IDS"),
        (dict(input_sha256=""), "MISSING"),
        (dict(input_sha256="z" * 64), "INVALID: input_sha256"),
        (dict(git_commit="abcd"), "INVALID: git_commit"),
    ],
)
def test_export_requires_verifiable_inputs(change, reason, tmp_path):
    args = {
        **inputs(),
        "outdir": tmp_path,
        "allow_reduced_resampling_for_testing": False,
        "n_bootstrap": 2000,
        "n_permutations": 10000,
        "input_sha256": "0" * 64,
        "git_commit": "1" * 40,
        "execution_command": "synthetic",
        **change,
    }
    with pytest.raises(ValueError, match=reason):
        module.run_continuous_vas_models(**args)
    assert not list(tmp_path.iterdir())


def test_persistence_missing_history_and_formal_roundtrip(tmp_path):
    args = inputs()
    args["physiology_features"] = args["physiology_features"][:, 0, :]
    args["target_mask"][0, 0] = False
    args.update(
        n_bootstrap=2000,
        n_permutations=10000,
        minimum_gain_mae=0.0,
        gain_alpha=0.05,
        input_sha256="0" * 64,
        git_commit="1" * 40,
        execution_command="synthetic",
        outdir=tmp_path,
        allow_reduced_resampling_for_testing=False,
    )
    result = module.run_continuous_vas_models(**args)
    naive = [r for r in result["oof_predictions"] if r["model_id"] == "naive_persistence"]
    assert not naive[0]["evaluation_mask"] and np.isnan(naive[0]["prediction_raw"])
    assert sum(r["evaluation_mask"] for r in naive) == result["metrics"]["naive_persistence"]["evaluated_values"]
    for path in tmp_path.glob("*.json"):
        assert json.loads(path.read_text(), parse_constant=lambda name: pytest.fail(name)) is not None
    with pytest.raises(ValueError, match="PROVENANCE"):
        module.write_continuous_vas_derivatives(tmp_path, {**result, "provenance": {}})
    assert module._canonical_json([np.float32(np.inf), np.array([np.nan])]) == "[null,[null]]"
    with pytest.raises(ValueError, match="MISMATCH"):
        module._same_evaluation_mask(np.ones(2), np.zeros(2))
    assert np.isnan(module._subject_mae(np.full((1, 1), np.nan), np.array(["a"]), np.ones((1, 1), bool)))
    assert module._write_csv_gz(tmp_path / "empty.gz", []).exists()
