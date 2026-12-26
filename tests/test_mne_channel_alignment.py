"""Channel identity and measurement contracts at MNE boundaries."""

import csv

import numpy as np
import pytest

from fnirs_flow.adapters import mne_nirs_adapter as m
from fnirs_flow.adapters import mne_nirs_nuisance as n
from fnirs_flow.adapters.mne_nirs_analysis import first_level_glm


def raw(kind="fnirs_cw_amplitude", size=400, rate=10.0, seed=1):
    mne = pytest.importorskip("mne")
    hb = kind == "hb"
    names = [p + " " + x for p in ("S1_D1", "S2_D2") for x in (("hbo", "hbr") if hb else ("760", "850"))]
    info = mne.create_info(names, rate, ["hbo", "hbr"] * 2 if hb else kind)
    for index, ch in enumerate(info["chs"]):
        distance = 0.008 if index < 2 else 0.032
        ch["loc"][:10] = [distance / 2, 0, 0, 0, 0, 0, distance, 0, 0, 760 + 90 * (index % 2)]
    return mne.io.RawArray(np.random.default_rng(seed).uniform(0.1, 1.0, (4, size)), info, verbose=False)


@pytest.fixture
def adapter(tmp_path):
    return m.MneNirsAdapter(session="3", subject="01", outdir=tmp_path)


def test_hash_and_copy():
    r = raw()
    other = r.copy()
    other._data[1, 207] += 1
    assert m._compute_raw_hash(r) != m._compute_raw_hash(other)
    assert m._compute_raw_hash(r) != m._compute_raw_hash(raw(rate=8))
    assert m._compute_raw_hash(r) == m._compute_raw_hash(r.copy())
    assert len(m._compute_raw_hash(r)) == 64
    with pytest.raises(ValueError, match="preserve"):
        m._copy_raw_with_data(r, np.ones((4, 10)))


@pytest.mark.parametrize("kind", ["order", "time", "length", "units", "start"])
def test_od_and_intensity_must_align(adapter, kind):
    signal = raw()
    od = raw("fnirs_od")
    if kind == "order":
        od.reorder_channels(od.ch_names[2:] + od.ch_names[:2])
    if kind == "time":
        od = raw("fnirs_od", rate=9.0)
    if kind == "length":
        od = raw("fnirs_od", size=250)
    if kind == "units":
        od = signal
    if kind == "start":
        od = raw("fnirs_od", size=410).crop(tmin=1.0)
    with pytest.raises(ValueError, match="aligned"):
        adapter.compute_advanced_qc(signal, od=od)


@pytest.mark.parametrize(
    "method,kw",
    [
        ("compute_qc", dict(sci_threshold=-1.0)),
        ("compute_qc", dict(sd_distance_min=0.3)),
        ("compute_qc", dict(sd_distance_max=np.inf)),
        ("compute_qc", dict(min_sci_pass_rate=1.1)),
        ("compute_cv_qc", dict(cv_threshold=np.nan)),
        ("compute_sci_qc", dict(h_freq=5.0)),
        ("compute_advanced_qc", dict(sci_threshold=1.2)),
        ("compute_advanced_qc", dict(cv_threshold=-0.1)),
        ("apply_short_channel_regression", dict(method="unavailable")),
        ("apply_short_channel_regression", dict(short_channel_threshold=0.001, require_short_channels=True)),
        ("apply_motion_correction", dict(method="cbsi")),
        ("apply_motion_correction", dict(method="not_known")),
        ("apply_filter", dict(filter_type="unknown")),
        ("hb_stimulus_inference", {}),
        ("block_averaging", {}),
        ("block_averaging", dict(events=[], baseline_correction="invalid")),
        ("block_averaging", dict(events=[], baseline_window=[1.0])),
        ("block_averaging", dict(events=[dict(onset=1.0, duration=-1.0)])),
    ],
)
def test_invalid_parameters(adapter, method, kw):
    with pytest.raises(ValueError):
        getattr(adapter, method)(raw(), **kw)


def test_checks_and_transforms(adapter, monkeypatch):
    import mne

    signal = raw("fnirs_od")
    with pytest.raises(ValueError, match="Combined"):
        adapter.compute_advanced_qc(signal)
    clipped = signal.copy().filter(l_freq=None, h_freq=1, method="iir", verbose=False)
    with pytest.raises(ValueError, match="prior filter"):
        adapter.compute_sci_qc(clipped)
    signal.set_annotations(mne.Annotations([1.0], [0.0], ["BAD boundary"]))
    with pytest.raises(ValueError, match="continuous"):
        adapter.apply_motion_correction(signal)
    monkeypatch.setattr(m, "scalp_coupling_index", lambda r: np.array([0.8, 0.9, np.nan, 0.1]))
    result = adapter.compute_qc(signal, min_sci_pass_rate=0.5)
    assert result["sci_gate_passed"] and result["n_bad_channels"] == 2
    monkeypatch.setattr(m, "scalp_coupling_index", lambda r: np.ones(1))
    with pytest.raises(ValueError, match="channel"):
        adapter.compute_qc(signal)
    with pytest.raises(ValueError, match="channel"):
        adapter.compute_advanced_qc(raw(), od=raw("fnirs_od"))


def test_signal_pca(adapter, monkeypatch):
    r = raw("fnirs_od")

    def transform(x, n_components, threshold):
        assert n_components == 2 and threshold == 2.5
        return x * 2

    monkeypatch.setattr(m, "pca_motion_correction", transform)
    out = adapter.apply_motion_correction(r, method="pca", n_components=2, threshold=2.5)
    np.testing.assert_equal(out.get_data(), 2 * r.get_data())


@pytest.mark.parametrize(
    "values",
    [
        {"channels": [dict(channel_idx=0, beta=2.0), dict(channel_idx=1, beta=-4.0, p_value=0.01)]},
        {"A": dict(hbo_beta=3.0), "description": "synthetic"},
        {"channels": []},
    ],
)
def test_csv_fields_preserve_late_metrics(tmp_path, adapter, values):
    path = adapter.export_channel_results(values, tmp_path)
    assert "_ses-3" in path.name
    with path.open() as stream:
        rows = list(csv.DictReader(stream))
    if "channels" not in values:
        assert len(rows) == 1 and rows[0]["hbo_beta"] == "3.0"
    elif values["channels"]:
        assert rows[0]["p_value"] == "" and rows[1]["p_value"] == "0.01"
    else:
        assert not rows


def pca(r, k=1, threshold=0.01, **options):
    design = dict(design_matrix=np.ones((r.n_times, 1)), regressor_names=["constant"], conditions=[])
    return n.short_channel_pca_design(r, {**design, **options}, n_components=k, short_channel_threshold=threshold)


@pytest.mark.parametrize(
    "case",
    [
        "bad",
        "distance",
        "all_short",
        "separate",
        "units",
        "component",
        "name",
        "matrix",
        "rate",
        "duplicate",
        "fraction",
        "bool",
        "mask",
    ],
)
def test_reject_unusable_design(case):
    r = raw("hb")
    kwargs = {}
    if case == "bad":
        r.info["bads"] = r.ch_names[:2]
    if case == "distance":
        r.info["chs"][0]["loc"][6] = np.nan
    if case == "all_short":
        kwargs["threshold"] = 0.1
    if case == "separate":
        r._fnirs_flow_short_channel_regression = True
    if case == "units":
        r = raw()
    if case == "component":
        kwargs["k"] = 0
    if case == "name":
        kwargs["regressor_names"] = ["short_channel_pc_1"]
    if case == "matrix":
        kwargs["design_matrix"] = np.ones((9, 1))
    if case == "rate":
        kwargs["sfreq"] = 8.0
    if case == "fraction":
        kwargs["k"] = 1.5
    if case == "bool":
        kwargs["k"] = True
    if case == "mask":
        kwargs["qc_excluded_indices"] = [0, 1]
    if case == "duplicate":
        kwargs.update(regressor_names=["task", "task"], design_matrix=np.column_stack((r.times, np.ones(r.n_times))))
    with pytest.raises(ValueError):
        pca(r, **kwargs)


@pytest.mark.parametrize("power", [-660, 0, 660])
def test_scores_preserve_signal_units_and_exclusions(power):
    r = raw("hb")
    r._data[:2] = np.ldexp(r._data[:2], power)
    out = pca(r, qc_excluded_indices=[0])
    assert out["short_channel_pca"]["channels"] == [r.ch_names[1]]
    score = np.ldexp(out["design_matrix"][:, -1], -power)
    expected = np.ldexp(r.get_data()[1], -power)
    expected -= expected.mean()
    np.testing.assert_allclose(abs(score), abs(expected), rtol=1e-9, atol=1e-14)
    assert out["short_channel_pca"]["explained_variance_ratio"] == pytest.approx([1.0])
    assert first_level_glm(r, out)["channel_indices"] == [2, 3]


def test_nuisance_must_match_geometry():
    r = raw("hb")
    d = pca(r)
    r.info["chs"][0]["loc"][6] = 0.03
    with pytest.raises(ValueError, match="same haemoglobin"):
        first_level_glm(r, d)


def test_unavailable_signal_has_no_false_checksum():
    assert m._compute_raw_hash(object()) == ""


def test_pca_unrepresentable_scores_fail_closed():
    r = raw("hb")
    r._data[:2] = np.finfo(float).max
    r._data[:2, 0] = -np.finfo(float).max
    with pytest.raises(ValueError, match="numeric range"):
        pca(r)


def test_masked_short_reference_does_not_affect_targets(adapter):
    r = raw("hb")
    r.info["bads"] = [r.ch_names[0], r.ch_names[3]]
    result = adapter.apply_short_channel_regression(r, method="joint_ols")
    expected = m.short_channel_regression(r.get_data()[1:3], np.array([True, False]), "joint_ols")
    np.testing.assert_allclose(result.get_data()[1:3], expected)
    np.testing.assert_equal(result.get_data()[[0, 3]], r.get_data()[[0, 3]])
    r.info["bads"] = r.ch_names[:2]
    with pytest.raises(ValueError, match="No usable"):
        adapter.apply_short_channel_regression(r, require_short_channels=True)


def test_coupling_rejects_invalid_and_below_threshold_channels():
    from fnirs_flow.adapters.mne_nirs_preprocessing import detect_bad_channels

    result = detect_bad_channels(raw().get_data(), sci_values=np.array([0.8, 0.79, np.nan, 1.0]), fs=10.0)
    np.testing.assert_array_equal(result["sci_bad"], [False, True, True, False])
    assert result["bad_mask"][1:3].all()
