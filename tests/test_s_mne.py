"""MNE signal identity, actual block timing and diagnostic integrity."""

import builtins
from unittest.mock import Mock

import numpy as np
import pytest

from fnirs_flow.adapters import (
    mne_nirs_adapter as adapter,
)
from fnirs_flow.adapters import (
    mne_nirs_analysis as analysis,
)
from fnirs_flow.adapters import (
    mne_nirs_io as io,
)
from fnirs_flow.adapters import (
    mne_nirs_preprocessing as prep,
)
from fnirs_flow.adapters.qc_metrics import QCMetricsCalculator
from tests.test_mne_numerical_integrity import raw


def test_no_mne_returns_no_estimates_or_invented_versions(monkeypatch, tmp_path):
    original = builtins.__import__

    def missing(name, *args, **kwargs):
        if name.partition(".")[0] in {"mne", "mne_nirs", "mne_bids", "pywt", "sklearn"}:
            raise ImportError("missing backend")
        return original(name, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(builtins, "__import__", missing)
        versions = io.capture_versions()
        assert all(versions[key] == "not installed" for key in ("mne", "mne-nirs", "mne-bids"))
        for func in (
            io.read_raw_snirf,
            io.read_raw_nirx,
            io.get_dataset_path,
            prep.optical_density,
            prep.scalp_coupling_index,
            prep.temporal_derivative_distribution_repair,
            prep.beer_lambert_law,
            prep.source_detector_distances,
            prep.short_channels,
            prep.wavelet_motion_correction,
            prep.ica_motion_correction,
        ):
            with pytest.raises(ImportError, match="required"):
                func(None)
        qc = QCMetricsCalculator()
        assert qc.compute_sci(None) == qc.compute_sd_distances(None) == {}
    assert not io._channel_types(object())
    with pytest.raises(io.MneSignalStageError, match="unknown channels"):
        io.require_cw_intensity(object())
    pytest.importorskip("mne")
    from mne.datasets import fnirs_motor

    monkeypatch.setattr(fnirs_motor, "data_path", lambda: str(tmp_path))
    assert io.get_dataset_path() == tmp_path


def signal(chrom="hbo", *, order=(1, 2), sfreq=10, start=4):
    mne = pytest.importorskip("mne")
    t = np.arange(100.0)
    x = np.vstack([t, t + 2])
    names = [f"S{i}_D{i} {chrom}" for i in order]
    return mne.io.RawArray(
        x if chrom == "hbo" else -x / 2, mne.create_info(names, sfreq, chrom), first_samp=start, verbose=False
    )


def test_cbsi_and_block_compatibility_preserve_samples():
    handler = adapter.MneNirsAdapter()
    oxy, deoxy = signal(), signal("hbr")
    a, b = handler.apply_cbsi_correction(oxy, deoxy)
    np.testing.assert_allclose(a.get_data(), oxy.get_data())
    np.testing.assert_allclose(b.get_data(), deoxy.get_data())
    assert a.first_samp == b.first_samp == 4 and a is not oxy and b is not deoxy
    result = handler.apply_block_averaging(oxy, np.array([[20, 1, 1], [60, 1, 1]]), (-0.2, 0), (0, 0.3))
    assert result["n_trials"] == 2
    np.testing.assert_allclose(result["average"], [[1.5, 2.5, 3.5]] * 2)
    assert handler.artifacts.all()[-1].step_id == "block_averaging"


@pytest.mark.parametrize("change", [dict(start=3), dict(sfreq=5), dict(order=(2, 1)), dict(chrom="hbo")])
def test_cbsi_never_pairs_by_shape_alone(change):
    handler = adapter.MneNirsAdapter()
    with pytest.raises(ValueError, match="CBSI"):
        handler.apply_cbsi_correction(signal(), signal(**{"chrom": "hbr", **change}))
    assert not handler.artifacts.all()


def test_glm_retains_quality_failure_and_names_ar_channel(tmp_path, monkeypatch):
    import fnirs_flow.analysis.first_level_solvers as solver

    handler = adapter.MneNirsAdapter(outdir=tmp_path)
    design = dict(design_matrix=np.ones((6, 1)), conditions=[])
    with pytest.raises(analysis.GLMInputDataError):
        handler.fit_first_level_glm(raw(np.full((2, 6), np.nan)), design)
    assert any("nonfinite_value_count" in p.read_text() for p in tmp_path.rglob("*.json"))
    monkeypatch.setattr(solver, "fit_first_level", Mock(side_effect=np.linalg.LinAlgError("singular")))
    with pytest.raises(ValueError, match="channel index 0: singular"):
        analysis.first_level_glm(raw(np.arange(12.0).reshape(2, 6)), design, noise_model="ar1")


def test_filter_diagnostics_do_not_guess_kernel_length(monkeypatch):
    mne = pytest.importorskip("mne")
    handler = adapter.MneNirsAdapter()
    monkeypatch.setattr(adapter, "filter_raw", lambda item, **kw: item.copy())
    monkeypatch.setattr(mne.filter, "create_filter", Mock(side_effect=ValueError("unknown filter")))
    initial = signal()
    result = handler.apply_filter(initial, l_freq=0.1, h_freq=2)
    np.testing.assert_equal(initial.get_data(), result.get_data())
    record = handler.provenance.all()[-1]["parameters"]
    assert record["filter_length_samples"] is None and record["filter_length_seconds"] is None


def test_flat_channel_cannot_generate_cbsi_results():
    deoxy = signal("hbr")
    deoxy.apply_function(lambda x: np.zeros_like(x), picks=[1])
    with pytest.raises(ValueError, match="zero variance"):
        adapter.MneNirsAdapter().apply_cbsi_correction(signal(), deoxy)
