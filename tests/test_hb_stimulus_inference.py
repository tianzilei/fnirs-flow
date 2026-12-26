"""Unit and execution checks for exploratory inference and independent group fits."""

import json

import numpy as np
import pytest

from fnirs_flow.analysis.hb_stimulus import infer_hb_stimuli
from fnirs_flow.analysis.hrf import canonical_hrf

pytest.importorskip("scipy")


def _signals(fs, model, duration):
    rng = np.random.default_rng(122)
    n = int(fs * 180)
    z = np.zeros(n)
    impulse = np.convolve(canonical_hrf(fs, model), np.ones(max(1, round(duration * fs))))
    start = round(fs * 61)
    z[start:start + len(impulse)] = impulse / impulse.max()
    x = z + rng.normal(0, 0.015, (3, n))
    y = -0.45 * z + rng.normal(0, 0.01, (3, n))
    return x, y, start


@pytest.mark.parametrize("fs", [3.90625, 5, 10])
@pytest.mark.parametrize("model", ["spm", "glover"])
@pytest.mark.parametrize("duration", [0, 12, 60])
def test_variable_template_latency_and_sampling(fs, model, duration):
    x, y, start = _signals(fs, model, duration)
    rows = infer_hb_stimuli(x, y, fs, durations=(0, 12, 60), hrf_model=model, min_score=0.9)
    assert len(rows) == 1 and abs(rows[0]["sample"] - start) <= 1
    assert rows[0]["template_duration_s"] == duration
    assert rows[0]["support_count"] == 3 and rows[0]["origin"] == "hb_inferred"


def test_flat_common_mode_gaps_and_negative_responses():
    x, y, i = _signals(5, "glover", 0)
    assert not infer_hb_stimuli(x, x, 5)
    assert not infer_hb_stimuli(0 * x, 0 * y, 5)
    assert not infer_hb_stimuli(y, x, 5, min_score=0.9)
    assert infer_hb_stimuli(y, x, 5, min_score=0.9, polarity="either")[0]["polarity"] == "negative"
    y[:2, i + 10] = np.nan
    assert not infer_hb_stimuli(x, y, 5, min_score=0.9)
    with pytest.raises(ValueError, match="HB_WINDOW"):
        infer_hb_stimuli(x, y, 5, durations=(200,))
    with pytest.raises(ValueError, match="HB_PARAMETERS"):
        infer_hb_stimuli(x, y, 5, min_fraction=0)


def _hb():
    mne = pytest.importorskip("mne")
    x, y, _ = _signals(5, "glover", 0)
    names = [f"S{i}_D2 {kind}" for i in (1, 3, 7) for kind in ("hbo", "hbr")]
    return mne.io.RawArray(np.stack([x, y], axis=1).reshape(6, -1), mne.create_info(
        names, 5, ["hbo", "hbr"] * 3,
    ), verbose=False)


def test_candidate_atom_is_marker_blind_and_saves_separate_artifact(tmp_path):
    mne = pytest.importorskip("mne")
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.operations import OperationContext, create_default_registry
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    raw = _hb()
    atom = create_method_atom_library().create_atom("hb_stimulus_inference", atom_id="search")
    registry = create_default_registry()
    params = {"_inputs": {"haemoglobin": raw}, "min_score": 0.9}
    ctx = OperationContext(MneNirsAdapter(outdir=tmp_path), None, params)
    first = registry.execute(atom.operation, ctx)
    assert len(first["candidates"]) == 1
    raw.set_annotations(mne.Annotations([2, 89], [0, 4], ["A", "B"]))
    assert registry.execute(atom.operation, ctx) == first
    assert list(raw.annotations.description) == ["A", "B"]
    assert not list(tmp_path.glob("*events.tsv"))
    assert json.loads(next(tmp_path.glob("*hb_stimulus_candidates.json")).read_text()) == first
    raw.set_annotations(mne.Annotations([61], [10], ["BAD_motion"]))
    assert registry.execute(atom.operation, ctx)["candidates"] == []


def test_local_support_preserves_focal_response_and_excludes_short_and_bad_pairs():
    mne = pytest.importorskip("mne")
    from fnirs_flow.adapters.hb_stimulus import infer_recording

    x, y, start = _signals(5, "glover", 0)
    focal = np.stack([x, y], axis=1).reshape(6, -1)
    names = [f"S{i}_D1 {kind}" for i in range(1, 13) for kind in ("hbo", "hbr")]
    raw = mne.io.RawArray(np.pad(focal, ((0, 18), (0, 0))), mne.create_info(
        names, 5, ["hbo", "hbr"] * 12,
    ), verbose=False)
    for index, ch in enumerate(raw.info["chs"]):
        x_pos = 0.01 * (index // 2)
        length = 0.005 if index >= 22 else 0.03
        ch["loc"][3:9] = [x_pos, 0, 0, x_pos, length, 0]
    raw.info["bads"] = ["S11_D1 hbr"]
    assert not infer_recording(raw, support_mode="global", min_score=0.9)["candidates"]
    result = infer_recording(raw, support_mode="auto", min_score=0.9)
    assert result["support_mode_used"] == "local"
    assert result["pairs_excluded"] == ["S11_D1", "S12_D1"]
    (peak,) = result["candidates"]
    assert abs(peak["sample"] - start) <= 1
    assert peak["pair_count"] == 5 and peak["support_count"] == 3
    assert peak["evaluated_pairs"] in result["support_groups"]
    assert peak["support_pairs"] == ["S1_D1", "S2_D1", "S3_D1"]


def test_missing_geometry_warns_in_auto_and_fails_in_local():
    from fnirs_flow.adapters.hb_stimulus import infer_recording

    raw = _hb()
    fallback = infer_recording(raw, support_mode="auto", neighborhood_size=3)
    assert fallback["support_mode_used"] == "global" and "global" in fallback["warnings"][0]
    assert fallback["candidates"] == infer_recording(raw)["candidates"]
    with pytest.raises(ValueError, match="HB_GEOMETRY"):
        infer_recording(raw, support_mode="local", neighborhood_size=3)
    with pytest.raises(ValueError, match="HB_PARAMETERS"):
        infer_recording(raw, support_mode="auto", neighborhood_size=1)


def test_explicit_qc_preserves_channel_identities():
    from fnirs_flow.adapters.mne_nirs_analysis import first_level_glm, qc_exclusion_indices

    raw = _hb()
    names = [f"S{i}_D2 {w}" for i in (3, 7, 1) for w in (710, 890)]
    report = {"channel_names": names, "bad_channel_mask": [True] + [False] * 5}
    excluded = qc_exclusion_indices(raw, report)
    assert excluded == [2, 3]
    dm = {"conditions": ["trend"], "design_matrix": np.column_stack([raw.times, np.ones(len(raw.times))])}
    assert first_level_glm(raw, dm)["channel_indices"] == list(range(6))
    adjusted = first_level_glm(raw, {**dm, "qc_excluded_indices": excluded})
    assert adjusted["channel_indices"] == [0, 1, 4, 5]
    assert adjusted["data_quality"]["qc_excluded_indices"] == [2, 3]
    with pytest.raises(ValueError, match="QC_NO_USABLE_PAIRS"):
        first_level_glm(raw, {**dm, "qc_excluded_indices": list(range(6))})
    report["channel_names"][0] = "S4_D2 710"
    with pytest.raises(ValueError, match="QC_PAIR_MISMATCH"):
        qc_exclusion_indices(raw, report)


def test_invalid_pairs_and_underresolved_templates():
    x = np.zeros((2, 100))
    with pytest.raises(ValueError, match="HB_PAIRS"):
        infer_hb_stimuli(x, x[:, 1:], 1)
    with pytest.raises(ValueError, match="HB_PAIRS"):
        infer_hb_stimuli(x, x, 1, pair_names=["a", "a"])
    for groups in ([], [[]], [[True]], [[0, 0]], [[2]]):
        with pytest.raises(ValueError, match="HB_PAIRS"):
            infer_hb_stimuli(x, x, 1, support_groups=groups)
    for rate in (1 / 32, 1 / 30):
        with pytest.raises(ValueError, match="HB_TEMPLATE"):
            infer_hb_stimuli(x, x, rate)
    with pytest.raises(ValueError, match="HB_WINDOW"):
        infer_hb_stimuli(x[:, :39], x[:, :39], 1)


def test_degenerate_templates_and_constant_projections():
    from fnirs_flow.analysis.hb_stimulus import _scores

    trace = np.array([[1., 0., -1., 0., 1., 0., -1.]])
    with pytest.raises(ValueError, match="HB_TEMPLATE"):
        _scores(trace, np.arange(4.))
    projection = np.full((1, 5), np.nan)
    # Successive second differences of a quadratic have zero spread.
    scores = _scores(np.arange(7.)[None, :] ** 2, np.array([0., 1., 0.]), projection_sd=projection)
    np.testing.assert_allclose(scores, -1)
    assert np.isnan(projection).all()


def test_overlapping_templates_do_not_count_the_same_peak_twice():
    x, y, start = _signals(5, "glover", 0)
    rows = infer_hb_stimuli(x, y, 5, durations=(0, 1), min_score=0.9)
    assert len(rows) == 1 and rows[0]["sample"] == start


def test_generic_nested_mixed_effects(tmp_path):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("statsmodels")
    from fnirs_flow.analysis.mixed_model import fit_mixed_model
    from fnirs_flow.cli_parser import main

    rng = np.random.default_rng(42)
    records = []
    for i in range(24):
        intercept = rng.normal(0, 2)
        for block in range(2):
            nested = rng.normal()
            exposure = (i + block) % 2
            for t in range(4):
                y = intercept + nested + 0.7 * t + 1.3 * exposure * t + rng.normal(0, 0.12)
                records.append(dict(site=i, block=block, exposure=exposure, time=t, y=y * 1e-6))
    frame = pd.DataFrame(records)
    table = tmp_path / "observations.tsv"
    frame.to_csv(table, sep="\t", index=False)
    out = tmp_path / "model.json"
    assert main(["fit-mixed", str(table), "--outcome", "y", "--group", "site", "--nested", "block",
                 "--factor", "exposure", "--covariate", "time", "--interaction", "exposure:time",
                 "--output", str(out)]) == 0
    result = json.loads(out.read_text())
    assert set(result["random_intercept_variances"]) == {"site", "site:block"}
    coefficient = next(row for row in result["fixed_effects"] if ":" in row["term"])
    assert coefficient["estimate"] == pytest.approx(1.3e-6, abs=1e-7)
    with pytest.raises(ValueError, match="MIXED_NESTING"):
        fit_mixed_model(frame.assign(one=1), outcome="y", group="site", nested="one")


def test_candidate_outputs_are_independent_for_different_atom_ids(tmp_path):
    from hashlib import sha256
    from pathlib import Path

    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.operations import OperationContext, create_default_registry

    raw = _hb()
    adapter = MneNirsAdapter(outdir=tmp_path)
    registry = create_default_registry()
    for key, duration in (("a/b", 0), ("a_b", 5)):
        params = {"_inputs": {"haemoglobin": raw}, "_atom_id": key, "durations": [duration]}
        registry.execute("hb_stimulus_inference", OperationContext(adapter, None, params))
    records = adapter.artifacts.all()
    assert len({record.artifact_id for record in records}) == len({r.path for r in records}) == 2
    for record, duration in zip(records, [0, 5], strict=True):
        path = Path(record.path)
        assert path.parent == tmp_path.resolve()
        assert sha256(path.read_bytes()).hexdigest() == record.sha256
        assert json.loads(path.read_text())["parameters"]["durations"] == [duration]
