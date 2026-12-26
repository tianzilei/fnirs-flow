"""Regression and CW/OD input paths, including censored samples."""

import numpy as np
import pytest

from fnirs_flow.adapters import hb_stimulus as hb


@pytest.mark.parametrize("factor", [1e-240, 1e240, 1.0])
def test_nearest_regression_preserves_orthogonal_signal(factor):
    layout = (np.array([[0.0, 0.0, 0.0], [0.01, 0.0, 0.0]]), np.array([True, False]))
    nuisance = np.array([-1.0, 0.0, 1.0, 0.0, np.nan])
    independent = np.array([1.0, -1.0, 1.0, -1.0, 2.0])
    data = np.vstack([(independent + np.nan_to_num(nuisance) * 3 + 5) / factor, nuisance * factor])
    reference = data[1].copy()
    links = hb._regress_nearest([data], ["L", "S"], layout, 11)
    np.testing.assert_allclose(data[0, :4] * factor, independent[:4], atol=1e-12)
    assert np.isnan(data[0, -1])
    np.testing.assert_equal(data[1], reference)
    assert links == [dict(target="L", reference="S", distance_mm=10.0)]


def raw_signal(kind="fnirs_od", distance=0.03):
    mne = pytest.importorskip("mne")
    kinds = ["hbo", "hbr"] if kind == "hb" else [kind] * 2
    names = ["S1_D1 " + suffix for suffix in (["hbo", "hbr"] if kind == "hb" else ["760", "850"])]
    raw = mne.io.RawArray(
        np.random.default_rng(42).uniform(0.5, 1.5, (2, 400)), mne.create_info(names, 10, kinds), verbose=False
    )
    for channel, wavelength in zip(raw.info["chs"], (760, 850), strict=True):
        channel["loc"][:10] = [distance / 2, 0, 0, 0, 0, 0, distance, 0, 0, wavelength]
    return raw


@pytest.mark.parametrize("kind", ["fnirs_od", "fnirs_cw_amplitude", "hb"])
def test_preparation_order_and_original_data(kind, monkeypatch):
    from fnirs_flow.adapters import mne_nirs_analysis
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    raw = raw_signal(kind)
    original = raw.get_data()
    operations = []

    def step(signal, **kw):
        operations.append(kw)
        return signal

    for name in ("apply_filter", "apply_motion_correction", "compute_qc"):
        monkeypatch.setattr(MneNirsAdapter, name, staticmethod(step))
    monkeypatch.setattr(mne_nirs_analysis, "qc_exclusion_indices", lambda signal, qc: [])

    def inspect(hbo, hbr, fs, **kw):
        assert fs == 10 and kw["pair_names"] == ["S1_D1"]
        assert hbo.shape == hbr.shape == (1, 400)
        assert np.isfinite(hbo).all() and np.isfinite(hbr).all()
        return []

    monkeypatch.setattr(hb, "infer_hb_stimuli", inspect)
    kwargs = dict(tddr=False) if kind == "fnirs_od" else dict(bandpass=[0.1, 1])
    if kind == "fnirs_cw_amplitude":
        kwargs["sci_threshold"] = 0.8
    result = hb.infer_recording(raw, **kwargs)
    assert result["pairs_used"] == ["S1_D1"]
    np.testing.assert_equal(raw.get_data(), original)
    expected = [dict(sci_threshold=0.8), dict(method="tddr")] if kind == "fnirs_cw_amplitude" else []
    if kind != "fnirs_od":
        expected.append(dict(l_freq=0.1, h_freq=1))
    assert operations == expected


@pytest.mark.parametrize(
    "kind,kw,error",
    [
        ("hb", dict(sci_threshold=0.9), "SCI"),
        ("eeg", {}, "INPUT"),
        ("hb", dict(pairs=["wrong"]), "PAIRS"),
        ("hb", dict(pairs=[]), "PAIRS"),
        ("hb", dict(short_regression="all"), "PARAMETERS"),
        ("fnirs_od", dict(ppf=0), "PPF"),
        ("fnirs_od", dict(ppf=True), "PPF"),
    ],
)
def test_unsupported_parameters(kind, kw, error):
    with pytest.raises(ValueError, match="HB_" + error):
        hb.infer_recording(raw_signal(kind), tddr=False, **kw)


@pytest.mark.parametrize("distance", [0.0, 30.0, 0.03])
def test_bad_geometry(distance):
    raw = raw_signal(distance=distance)
    if distance == 0.03:
        raw.info["chs"][1]["loc"][7] = 0.001
    with pytest.raises(ValueError, match="HB_GEOMETRY"):
        hb.infer_recording(raw, tddr=False)


def test_reject_duplicate_and_incomplete_layout(monkeypatch):
    signal = raw_signal("hb", distance=0)
    pairs = {"p": {"hbo": 0, "hbr": 1}}
    assert hb._geometry(signal, pairs, ["p"]) is None
    assert hb._neighborhoods((np.zeros((3, 3)), np.ones(3, bool)), 3) is None
    with pytest.raises(ValueError, match="GEOMETRY"):
        hb._regress_nearest([], [], None, 10)
    monkeypatch.setattr(signal, "copy", lambda: signal)
    monkeypatch.setattr(signal, "get_channel_types", lambda: ["hbo", "hbr", "hbo"])
    signal.info["ch_names"].append("S1_D1 other")
    with pytest.raises(ValueError, match="duplicate"):
        hb.infer_recording(signal)
