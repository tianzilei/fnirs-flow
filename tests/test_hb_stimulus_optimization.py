"""Numerical checks for optional CBSI scoring, nearest-short regression and evaluation."""

import json

import numpy as np
import pytest

from fnirs_flow.adapters.hb_stimulus import infer_recording
from fnirs_flow.analysis.hb_stimulus import infer_hb_stimuli, match_onsets
from fnirs_flow.analysis.hrf import canonical_hrf
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters

pytest.importorskip("scipy")


def _fixture():
    t = np.arange(900) / 5
    h = canonical_hrf(5, "glover")
    response = np.zeros_like(t)
    response[300 : 300 + len(h)] = h
    noise = np.sin(2 * np.pi * t / 3)
    return response, noise


@pytest.mark.parametrize("sign", [1, -1])
def test_cbsi_does_not_let_shared_noise_mask_an_antiphase_response(sign):
    z, noise = _fixture()
    o, r = sign * z + 2 * noise, -sign * z + 2 * noise
    assert infer_hb_stimuli(o, r, 5, polarity="either", min_score=0.8) == []
    opts = dict(score_mode="cbsi", polarity="either", min_score=0.8)
    (row,) = infer_hb_stimuli(o, r, 5, **opts)
    assert abs(row["sample"] - 300) <= 1
    assert row["polarity"] == ("positive" if sign == 1 else "negative")
    assert sign * row["hbo_r"] > 0 and sign * row["hbr_r"] < 0
    assert sign * row["contrast_r"] > 0.99 and row["projection_sd"] >= 1.5
    # Constant offsets and separate positive unit conversions leave the result unchanged.
    (scaled,) = infer_hb_stimuli(o * 1e-6 + 0.01, r * 1e-4 - 0.3, 5, **opts)
    assert scaled["sample"] == row["sample"]
    assert scaled["score"] == pytest.approx(row["score"])
    assert not infer_hb_stimuli(o, r, 5, **opts, min_projection_sd=20)
    o[315] = np.nan
    assert not infer_hb_stimuli(o, r, 5, **opts)


def test_cbsi_requires_measured_direction_in_both_chromophores():
    z, noise = _fixture()
    for r in (z, z * 0.01, np.zeros_like(z), z + noise):
        # A difference alone can appear HRF-shaped even when both traces increase.
        rows = infer_hb_stimuli(z, r, 5, score_mode="cbsi", min_projection_sd=0)
        assert not any(abs(row["sample"] - 300) < 3 for row in rows)
    assert not infer_hb_stimuli(z, np.full_like(z, np.nan), 5, score_mode="cbsi")


def _probe():
    mne = pytest.importorskip("mne")
    z, noise = _fixture()
    names = [f"S{i}_D1 {kind}" for i in (1, 2, 3, 4, 5) for kind in ("hbo", "hbr")]
    data = np.vstack([[z + noise, -0.4 * z + noise]] * 3 + [[noise, noise], [z, -z]])
    raw = mne.io.RawArray(data, mne.create_info(names, 5, ["hbo", "hbr"] * 5), verbose=False)
    for index, ch in enumerate(raw.info["chs"]):
        i = index // 2
        x = [0, 0.003, 0.006, 0.003, 0.08][i]
        half = 0.015 if i < 3 else 0.004
        ch["loc"][3:9] = [x, -half, 0, x, half, 0]
    return raw


def test_regression_uses_only_the_nearest_good_short_pair_and_preserves_the_input():
    import mne

    raw = _probe()
    original = raw.get_data().copy()
    options = dict(
        short_regression="nearest", score_mode="cbsi", support_mode="local", neighborhood_size=3, min_score=0.95
    )
    receipt = infer_recording(raw, **options)
    assert receipt["pairs_used"] == ["S1_D1", "S2_D1", "S3_D1"]
    assert {r["reference"] for r in receipt["short_references"]} == {"S4_D1"}
    assert max(r["distance_mm"] for r in receipt["short_references"]) == pytest.approx(3)
    (peak,) = receipt["candidates"]
    assert peak["support_count"] == 3 and abs(peak["sample"] - 300) <= 1
    np.testing.assert_array_equal(original, raw.get_data())
    raw.set_annotations(mne.Annotations([60, 120], [1, 1], ["task", "cue"]))
    assert infer_recording(raw, **options) == receipt
    raw.set_annotations(mne.Annotations([60], [1], ["BAD_motion"]))
    assert infer_recording(raw, **options)["candidates"] == []
    raw.info["bads"] = ["S4_D1 hbr"]
    with pytest.raises(ValueError, match="max_short_distance_mm"):
        infer_recording(raw, **options)
    raw._fnirs_flow_short_channel_regression = True
    with pytest.raises(ValueError, match="already applied"):
        infer_recording(raw, **options)


def test_nearest_and_bandpass_fail_clearly_on_unsuitable_inputs():
    raw = _probe()
    with pytest.raises(ValueError, match="HB_BANDPASS"):
        infer_recording(raw, bandpass=[0.01, 3])
    with pytest.raises(ValueError, match="HB_SHORT"):
        infer_recording(raw, pairs=["S1_D1", "S2_D1"], short_regression="nearest")
    raw._data[6] = 0
    with pytest.raises(ValueError, match="variation"):
        infer_recording(raw, short_regression="nearest")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("score_mode", "other"),
        ("short_regression", "other"),
        ("max_short_distance_mm", -1),
        ("min_projection_sd", float("nan")),
        ("min_projection_sd", -1),
        ("min_projection_sd", True),
    ],
)
def test_validate_timing_options(field, value):
    with pytest.raises(ValueError, match=field):
        resolve_builtin_parameters("hb_stimulus_inference", {field: value})


def test_compiled_handler_and_methods_include_only_selected_procedures(tmp_path):
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.analysis_methods import _step
    from fnirs_flow.execution.operations import OperationContext, create_default_registry
    from fnirs_flow.reporting.analysis_methods import _describe

    options = dict(
        short_regression="nearest",
        score_mode="cbsi",
        support_mode="local",
        neighborhood_size=3,
        max_short_distance_mm=10,
        min_projection_sd=1.2,
    )
    op = "hb_stimulus_inference"
    ctx = OperationContext(MneNirsAdapter(outdir=tmp_path), None, {**options, "_inputs": {"haemoglobin": _probe()}})
    receipt = create_default_registry().execute(op, ctx)
    assert receipt["method"] == "cbsi_hrf_v1" and receipt["min_projection_sd"] == 1.2
    assert receipt["max_short_distance_mm"] == 10 and receipt["short_references"]
    assert json.loads(next(tmp_path.glob("*hb_stimulus_candidates.json")).read_text()) == receipt
    step = _step(dict(operation=op, parameters=options))
    assert _describe(step)[1] == "aide"
    assert "10.1016/j.neuroimage.2009.11.050" in step.references
    assert "10.1016/j.neuroimage.2011.08.095" in step.references
    legacy = _step(dict(operation=op, parameters={}))
    assert not legacy.references and "min_projection_sd" not in legacy.settings


def test_one_to_one_scoring_and_empty_cases():
    assert match_onsets([], [], 3) == []
    assert match_onsets([3], [], 3) == []
    assert match_onsets([2, 4], [3, 2], 3) == [-1, 0]
    assert match_onsets([2], [4, 3], 3) == [1]
    assert match_onsets([5], [8], 3) == [3]
    assert match_onsets([5], [8.1], 3) == []


def test_cli_runs_the_same_score_on_unlabelled_input(tmp_path, monkeypatch):
    from fnirs_flow.adapters import mne_nirs_io
    from fnirs_flow.cli_parser import main

    source = tmp_path / "probe.snirf"
    source.touch()
    raw = _probe()
    monkeypatch.setattr(mne_nirs_io, "read_raw_snirf", lambda *args, **kwargs: raw)
    out = tmp_path / "cli"
    assert (
        main(
            [
                "infer-stimuli",
                str(source),
                "--outdir",
                str(out),
                "--neighborhood-size",
                "3",
                "--score-mode",
                "cbsi",
                "--short-regression",
                "nearest",
            ]
        )
        == 0
    )
    result = json.loads(next(out.rglob("*hb_candidates.json")).read_text())
    assert result["method"] == "cbsi_hrf_v1"
    assert result["short_regression"] == "nearest"
    assert "at rest" in result["interpretation"]
    assert any(abs(row["sample"] - 300) <= 1 for row in result["candidates"])


@pytest.mark.parametrize("group", [[], [0.5], [True], [-1], [1], [0, 0]])
def test_invalid_support_indices_fail_before_scoring(group):
    with pytest.raises(ValueError, match="HB_PAIRS"):
        infer_hb_stimuli(*_fixture(), 5, support_groups=[group])


def test_matching_rejects_invalid_observations_and_tolerances():
    for targets, predictions, tolerance in [([np.nan], [0], 1), ([0], [[1]], 1), ([0], [1], -1)]:
        with pytest.raises(ValueError, match="finite onset"):
            match_onsets(targets, predictions, tolerance)
