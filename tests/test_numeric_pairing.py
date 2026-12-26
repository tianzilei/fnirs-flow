"""Exercise production QC and pair exclusion using the golden integration fixture."""

import copy

import pytest

from fnirs_flow.execution import processed_hb_pipeline as p


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    from tests.integration.test_processed_hb_golden_path import (
        test_processed_hb_discover_dry_run_run_golden_path as build,
    )

    root = tmp_path_factory.mktemp("golden")

    class Prepared(Exception):
        pass

    def prepared(*args):
        raise Prepared()

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(build.__globals__, "run_processed_hb", prepared)
        with pytest.raises(Prepared):
            build(root, patch)
    ctx = p.load_run_context(root / "project/compiled", root / "project", None)
    [run] = p.select_records(ctx.manifest, None, None, None, None)
    return ctx, run


@pytest.fixture
def scenario(setup, monkeypatch, tmp_path):
    ctx, run = copy.deepcopy(setup)
    monkeypatch.setattr(p, "publish_run", lambda published: published)

    def process(**overrides):
        selected = run.model_copy(update=overrides)
        return p._process_records(ctx, [selected], tmp_path, None, None, None, lambda: None)

    return ctx, process


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("input_sha256", "0" * 64, "INPUT_SHA256_MISMATCH"),
        ("expected_channel_count", None, "EXPECTED_CHANNEL_COUNT_NOT_CONFIGURED"),
        ("expected_channel_count", 21, "CHANNEL_COUNT_MISMATCH"),
        ("artifact_mask_uri", "", "ARTIFACT_MASK_MISSING"),
        ("artifact_mask_sha256", "0" * 64, "ARTIFACT_MASK_SHA256_MISMATCH"),
        ("channel_annotation_path", "", "CHANNEL_MAPPING_NOT_CONFIGURED"),
        ("hbt_absolute_tolerance", 0.0, "HBT_TOLERANCE_EXCEEDED"),
        ("windows", [], None),
    ],
)
def test_frozen_inputs(scenario, key, value, code):
    ctx, process = scenario
    options = {}
    if key == "hbt_absolute_tolerance":
        ctx.preset["qc_gates"][key] = value
    elif key in ("input_sha256", "artifact_mask_sha256", "artifact_mask_uri"):
        options[key] = value
    else:
        ctx.preset[key] = value
    summary = process(**options)
    reasons = {r["reason_code"] for r in summary.rows["exclusions"]}
    if key == "channel_annotation_path":
        assert "WINDOW_BRANCH_FAILED" in reasons
        assert any(row["message"] == code for row in summary.rows["exclusions"])
    elif code:
        assert code in reasons
    if key.startswith("artifact_") or key in ("channel_annotation_path", "windows"):
        assert summary.successful_records == {"F1"} and summary.rows["estimates"]
    else:
        assert not summary.successful_records and not summary.rows["estimates"]


@pytest.mark.parametrize("kind", ["covariance", "weights", "whitening"])
def test_bad_partner(monkeypatch, scenario, kind):
    ctx, process = scenario
    orig = p.fit_first_level
    calls = 0

    def bad(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2 and kind == "covariance":
            return dict(calculation_status="fail", reason_code="COVARIANCE_UNSTABLE")
        fit = orig(*args, **kwargs)
        if calls == 2 and kind == "weights":
            fit["weights"] = [0.25] * len(fit["weights"])
        if calls == 2 and kind == "whitening":
            fit["initial_residuals"] = [0.0, 1.0, 0.0, -1.0, 0.0, 1.0, 0.0, -1.0]
            fit["whitened_residuals"] = list(range(8))
        return fit

    monkeypatch.setattr(p, "fit_first_level", bad)
    ctx.preset["qc_gates"]["low_weight_fraction_max"] = 0.99
    summary = process()
    rows = summary.rows
    codes = {r["reason_code"] for r in rows["exclusions"]}
    reason = {
        "covariance": "COVARIANCE_UNSTABLE",
        "weights": "LOW_WEIGHT_FRACTION_EXCEEDED",
        "whitening": "WHITENING_IMPROVEMENT_INSUFFICIENT",
    }[kind]
    assert reason in codes and "HBO_HBR_PAIRING_FAILURE" in codes
    assert not summary.successful_records and not summary.successful_pairs
    first = rows["estimates"][0]
    for table in ("estimates", "covariance", "contrasts", "residual_qc"):
        failed = [r for r in rows[table] if r["channel"] == first["channel"] and r["model_id"] == first["model_id"]]
        assert failed and all(r["qc_status"] == "fail" and r["reason_code"] for r in failed)
