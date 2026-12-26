"""Executable API contracts against the pinned Cedalion distribution."""


import numpy as np
import pytest

pytest.importorskip("cedalion")
import cedalion  # noqa: E402
import cedalion.dataclasses as cdc  # noqa: E402
import pandas as pd  # noqa: E402
import xarray as xr  # noqa: E402
from cedalion import units  # noqa: E402

from fnirs_flow.acquisition.exports import write_snirf  # noqa: E402
from fnirs_flow.acquisition.signals import OpticalSignal  # noqa: E402
from fnirs_flow.adapters import cedalion_steps as steps  # noqa: E402
from fnirs_flow.adapters.cedalion_adapter import CedalionAdapter  # noqa: E402
from fnirs_flow.adapters.cedalion_io import CedalionDataContract  # noqa: E402

pytestmark = pytest.mark.cedalion


@pytest.fixture
def recording():
    time = np.arange(1000) / 10
    wave = 100 + np.sin(2 * np.pi * time) + 0.1 * np.sin(2 * np.pi * 0.1 * time)
    values = np.broadcast_to(wave, (2, 2, len(time))).copy()
    values[1, 1] += 0.1 * np.cos(2 * np.pi * time)
    amp = cdc.build_timeseries(values, ["channel", "wavelength", "time"], time,
                               ["S1D1", "S1D2"], "V", "s", {"wavelength": [760., 850.]})
    amp = amp.assign_coords(source=("channel", ["S1", "S1"]), detector=("channel", ["D1", "D2"]))
    geo = cdc.build_labeled_points([[0, 0, 0], [30, 0, 0], [10, 0, 0]], units="mm",
                                   labels=["S1", "D1", "D2"],
                                   types=[cdc.PointType.SOURCE, cdc.PointType.DETECTOR, cdc.PointType.DETECTOR])
    rec = cdc.Recording(geo3d=geo)
    rec.set_timeseries("amp", amp)
    return rec


@pytest.mark.parametrize("as_recording", [False, True])
def test_filter_matches_current_cedalion_api(recording, as_recording):
    from cedalion.sigproc.frequency import freq_filter

    expected = freq_filter(recording["amp"], 0.1 * units.Hz, 2 * units.Hz)
    result = steps.apply_filter(recording if as_recording else recording["amp"], 0.1, 2)
    xr.testing.assert_identical(result["amp"] if as_recording else result, expected)


def test_tddr_and_sci_match_upstream(recording):
    from cedalion.sigproc.motion import tddr
    from cedalion.sigproc.quality import sci

    for actual, expected in zip(steps.compute_sci(recording, 2, 0.8),
                                sci(recording["amp"], 2 * units.s, 0.8), strict=True):
        xr.testing.assert_identical(actual, expected)
    steps.intensity_to_od(recording)
    expected = tddr(recording["od"])
    xr.testing.assert_identical(steps.motion_correction_tddr(recording)["od"], expected)


def test_data_contract_reads_recording_coordinates(recording):
    steps.od_to_concentration(steps.intensity_to_od(recording))
    assert CedalionDataContract.get_chromophores(recording) == ["HbO", "HbR"]
    assert CedalionDataContract.get_wavelengths(recording) == [760., 850.]
    assert CedalionDataContract.get_channel_labels(recording) == ["S1D1", "S1D2"]
    assert CedalionDataContract.get_sampling_frequency(recording) == pytest.approx(10)


def test_unit_ppf_retains_measured_distance(recording):
    steps.intensity_to_od(recording)
    reference = steps.od_to_concentration(recording, [2, 4], output_key="control")["control"]
    actual = steps.od_to_concentration(recording, {"850": 2, "760": 1})["conc"]
    xr.testing.assert_allclose(actual, reference * 2)
    assert actual.attrs["fnirs_flow_dpf"] == [1, 2]


@pytest.mark.parametrize("ppf", [True, [1], [0, 1], np.nan, [1, np.inf], {760: 3}])
def test_invalid_factors(recording, ppf):
    with pytest.raises(RuntimeError, match="ppf"):
        steps.od_to_concentration(steps.intensity_to_od(recording), ppf=ppf)


def test_invalid_nonpositive_policy_fails_for_positive_data(recording):
    with pytest.raises(RuntimeError, match="nonpositive_policy"):
        steps.intensity_to_od(recording, nonpositive_policy="ignore")


def test_ica_requires_an_explicit_wavelength_selection(recording):
    with pytest.raises(RuntimeError, match="select a wavelength or chromophore"):
        steps.ica_decomposition(recording["amp"])


@pytest.mark.parametrize("length_unit", ["mm", "m"])
def test_project_snirf_export_and_cedalion_file_roundtrip(recording, tmp_path, length_unit):
    data = recording["amp"].pint.dequantify().transpose("time", "channel", "wavelength").values
    signal = OpticalSignal(data, recording["amp"].time.values,
                           [{"channel_id": i, "source_id": "S1", "detector_id": f"D{i}"} for i in (1, 2)],
                           np.array([760., 850.]), metadata={})
    geometry = {"unit": "mm", "source_frame": "device",
                "optodes": {"S1": [0, 0, 0], "D1": [30, 0, 0], "D2": [10, 0, 0]}}
    path = write_snirf(signal, tmp_path / "input.snirf", geometry=geometry, length_unit=length_unit)
    assert CedalionDataContract.validate_snirf_input(path) == []
    read = CedalionDataContract.create_recording_from_snirf(path)
    np.testing.assert_allclose(read["amp"].pint.dequantify().transpose("time", "channel", "wavelength"), data)
    distances = steps.compute_channel_distances(read["amp"], read.geo3d).pint.to("mm").pint.dequantify()
    np.testing.assert_allclose(distances, [30, 10])
    target = CedalionDataContract.recording_to_snirf(read, tmp_path / "roundtrip.snirf")
    reread = CedalionDataContract.create_recording_from_snirf(target)
    xr.testing.assert_allclose(reread["amp"], read["amp"])
    with pytest.raises(FileExistsError):
        CedalionDataContract.recording_to_snirf(read, target)


def test_glm_design_and_fit_use_current_argument_order(recording):
    from cedalion.models.glm import fit
    from cedalion.models.glm.design_matrix import drift_regressors, hrf_regressors

    rec = steps.od_to_concentration(steps.intensity_to_od(recording))
    ts = rec["conc"]
    stim = pd.DataFrame({"onset": [10., 40.], "duration": [5., 5.],
                         "trial_type": ["A", "A"], "value": [1., 1.]})
    basis = steps.create_glm_basis_function("gamma", tau_s=0., sigma_s=3., T_s=3.)
    expected = hrf_regressors(ts, stim, basis) & drift_regressors(ts, 1)
    actual = steps.create_glm_design_matrix(stim, basis, 1, timeseries=ts)
    xr.testing.assert_identical(actual.common, expected.common)
    without_drift = steps.create_glm_design_matrix(stim, basis, None, timeseries=ts)
    xr.testing.assert_identical(without_drift.common, hrf_regressors(ts, stim, basis).common)
    fitted = steps.fit_glm(actual, ts, max_jobs=1)
    direct = fit(ts, expected, noise_model="ols", max_jobs=1)
    for result, reference in zip(fitted.values.flat, direct.values.flat, strict=True):
        np.testing.assert_allclose(result.params, reference.params)
        np.testing.assert_allclose(result.cov_params(), reference.cov_params())
    adapter = CedalionAdapter()
    assert adapter.create_glm_basis_function("dirac_delta") is not None
    with pytest.raises(RuntimeError, match="confidence_level"):
        adapter.fit_glm(actual, ts, confidence_level=0.95)


def test_spoc_matches_the_upstream_estimator():
    from cedalion.sigdecomp.unimodal.spoc import SPoC

    rng = np.random.default_rng(42)
    ts = cdc.build_timeseries(rng.normal(size=(2, 1000)), ["channel", "time"],
                              np.arange(1000) / 10, ["C1", "C2"], "V", "s")
    target = xr.DataArray(rng.normal(size=10), dims="time", coords={"time": np.arange(10) * 10})
    expected = SPoC(n_comp=None).fit(ts.pint.dequantify(), target)
    for count in (1, 2):
        actual = steps.spoc_decomposition(ts, target, n_components=count)
        assert actual.shape == (count,)
        np.testing.assert_allclose(actual, expected[:count])
        np.testing.assert_allclose(steps.spoc_decomposition(ts, target * 1e-240, n_components=count), actual)


def test_artifact_wrapper_uses_explicit_event_timing(recording):
    from cedalion.sim.synthetic_artifact import add_artifact_direct, gen_spike

    timing = pd.DataFrame({"onset": [10.], "duration": [1.], "trial_type": ["spike"],
                           "value": [1.], "channel": [None]})
    actual = steps.generate_synthetic_artifacts(recording["amp"], artifact_types=["spike"],
                                                timing=timing, mode="manual")
    expected = add_artifact_direct(recording["amp"], (10., 1.), gen_spike)
    xr.testing.assert_identical(actual, expected)


def test_reconstruction_matches_current_cpu_api():
    from cedalion.dot.image_recon import ImageRecon

    rng = np.random.default_rng(42)
    sensitivity = xr.DataArray(rng.uniform(0.1, 2, (4, 3, 2)), dims=["channel", "vertex", "wavelength"],
                               coords={"channel": ["C1", "C2", "C3", "C4"], "wavelength": [760., 850.],
                                       "is_brain": ("vertex", [True, True, False])})
    od = sensitivity.sum("vertex")
    expected = ImageRecon(sensitivity, alpha_meas=0.001, alpha_spatial=0.01).reconstruct(od)
    actual = steps.reconstruct_image(sensitivity, od)
    xr.testing.assert_allclose(actual, expected)


def test_capability_detection_rejects_future_or_conflicting_versions(monkeypatch):
    from fnirs_flow.adapters import cedalion_capabilities as module

    # The expensive, real callable probes are exercised by CedalionAdapter above.
    monkeypatch.setattr(module, "_detect_supported_operations", lambda limitations: [])
    monkeypatch.setattr(cedalion, "__version__", "27.1.0")
    assert not module.detect_cedalion()["compatible"]
    monkeypatch.setattr(cedalion, "__version__", "26.5.1")
    versions = {"mne": "1.12.1", "numpy": "2.2.6"}
    monkeypatch.setattr(module.importlib.metadata, "version", versions.__getitem__)
    result = module.detect_cedalion()
    assert not result["compatible"]
    assert any("MNE" in limitation.upper() for limitation in result["limitations"])


def test_manual_photogrammetry_accepts_digitized_points_and_rejects_unlabelled_mesh(tmp_path):
    from types import SimpleNamespace

    landmarks = cdc.build_labeled_points(
        [[0., 70., 0.], [-70., 0., 0.], [70., 0., 0.], [0., 0., 80.]],
        crs="head", units="mm", labels=["Nz", "LPA", "RPA", "Cz"], types=[cdc.PointType.LANDMARK] * 4,
    )
    head = SimpleNamespace(landmarks=landmarks, scalp=SimpleNamespace(snap=lambda points: points))
    source = tmp_path / "points.txt"
    source.write_text("Nz: 0 70 0\nLPA: -70 0 0\nRPA: 70 0 0\nCz: 0 0 80\nS1: 10 50 20\nD1: 20 50 20\n")
    adapter = CedalionAdapter()
    result = adapter.photogrammetry_coregistration(str(source), head, method="fiducial_manual")
    optodes = result["optode_positions"]
    assert list(optodes.label.values) == ["S1", "D1"]
    np.testing.assert_allclose(optodes.pint.to("mm").pint.dequantify().values, [[10, 50, 20], [20, 50, 20]], atol=1e-4)
    source.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    with pytest.raises(RuntimeError, match="digitized points"):
        adapter.photogrammetry_coregistration(source, head, method="fiducial_manual")


@pytest.mark.parametrize("mode", ["wavelength", "distance"])
def test_invalid_source_geometry(recording, monkeypatch, mode):
    rec = recording
    steps.intensity_to_od(rec)
    if mode == "wavelength":
        rec.set_timeseries("invalid", rec["od"].assign_coords(wavelength=("wavelength", [760.0, 760.0])))
    else:
        original = cedalion.nirs.cw.channel_distances
        monkeypatch.setattr(cedalion.nirs.cw, "channel_distances", lambda *a, **kw: original(*a, **kw) * 0)
    with pytest.raises(
        RuntimeError, match="distinct positive wavelengths" if mode == "wavelength" else "source-detector distances"
    ):
        steps.od_to_concentration(rec, [6.0, 6.0], od_key="invalid" if mode == "wavelength" else "od")


@pytest.mark.parametrize("method,n", [("ARC_EBM", 6), ("ARC_ERBM", 4)])
def test_transposed_numpy_arrays(monkeypatch, method, n):
    from importlib import import_module

    module = import_module("cedalion.sigdecomp.multimodal." + method.lower())
    reference = np.arange(n, dtype=float).reshape(1, -1)

    def check(data, ref):
        assert data.shape == (2, 6)
        np.testing.assert_array_equal(ref, reference.T)
        return np.eye(2)

    monkeypatch.setattr(module, method.lower(), check)
    signal = np.vstack([np.arange(6.0), np.arange(6.0) ** 2])
    result = steps.multimodal_decomposition(signal, reference, method)
    np.testing.assert_array_equal(result, np.eye(2))


def test_nonpositive_samples_are_masked_and_counted(recording):
    amplitude = recording.get_timeseries("amp").copy(deep=True)
    amplitude.data.magnitude[0, 0, :2] = 0
    recording.set_timeseries("masked_amp", amplitude)
    steps.intensity_to_od(recording, amplitude_key="masked_amp", nonpositive_policy="nan")
    density = recording.get_timeseries("od")
    assert density.attrs["fnirs_flow_nonpositive_count"] == 2
    assert np.isnan(density.data[0, 0, :2]).all()
    assert np.isfinite(density.data[0, 0, 2:]).all()
