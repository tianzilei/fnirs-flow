"""Unit and axis checks against the optional Cedalion stack."""

from importlib import import_module
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters import cedalion_steps as steps

pytestmark = pytest.mark.cedalion
cedalion = pytest.importorskip("cedalion")
xr = pytest.importorskip("xarray")
pd = pytest.importorskip("pandas")


def sample():
    return xr.DataArray(
        np.arange(12.0).reshape(2, 6),
        dims=("channel", "time"),
        coords={"channel": ["C1", "C2"], "time": np.arange(6.0)},
    )


def test_recording_metadata():
    assert steps.get_recording_info(object())["dims"] == []
    a = sample().assign_coords(time=[0.0, 95.0, 200.0, 300.0, 400.0, 500.0])
    a.time.attrs["units"] = "ms"
    info = steps.get_recording_info(SimpleNamespace(timeseries={"od": a}, get_timeseries=lambda: a))
    assert info["sfreq"] == pytest.approx(10)
    assert info["duration_s"] == 0.5 and info["timeseries_keys"] == ["od"]
    assert info["channel_labels"] == ["C1", "C2"]
    with pytest.raises(ValueError):
        steps.get_recording_info(a.assign_coords(time=[0, 1, 1, 2, 3, 4]))


def test_snirf_and_intensity_selection(monkeypatch):
    io = import_module("cedalion.io")
    monkeypatch.setattr(io, "read_snirf", lambda path: [1, 2])
    with pytest.raises(RuntimeError, match="recording_index"):
        steps.read_snirf("multi")
    with pytest.raises(RuntimeError, match="non-positive"):
        steps.intensity_to_od(SimpleNamespace(get_timeseries=lambda name: sample()), nonpositive_policy="raise")


@pytest.mark.parametrize(
    "method,count,data",
    [
        ("bad", None, [[1]]),
        ("ERBM", 1, [[1, 2], [2, 3]]),
        ("EBM", None, [[1, np.inf]]),
        ("EBM", None, [[1, 2], [1, 2]]),
        ("ERBM", 2.0, [[1, 2, 3], [3, 1, 0]]),
    ],
)
def test_ica_contract(method, count, data):
    with pytest.raises(RuntimeError):
        steps.ica_decomposition(np.asarray(data), method, count)


@pytest.mark.parametrize("method,samples", [("ARC_EBM", 6), ("ARC_ERBM", 4)])
def test_arc_axis_order(monkeypatch, method, samples):
    module = import_module("cedalion.sigdecomp.multimodal." + method.lower())

    def inspect(data, ref):
        assert data.shape == (2, 6)
        assert ref.shape == (samples, 1)
        np.testing.assert_equal(ref[:, 0], np.arange(samples))
        return np.eye(2)

    monkeypatch.setattr(module, method.lower(), inspect)
    for ref in (np.arange(samples)[:, None], sample()[:1, :samples]):
        np.testing.assert_equal(steps.multimodal_decomposition(sample(), ref, method), np.eye(2))
    with pytest.raises(RuntimeError):
        steps.multimodal_decomposition(sample(), np.ones((1, 2)), method)


@pytest.mark.parametrize(
    "method,kw",
    [
        ("other", {}),
        ("ARC_EBM", dict(n_components=1)),
        ("MSPoC", dict(time_shifts=[0])),
        ("tCCA", dict(time_shifts=[np.nan])),
        ("MSPoC", dict(time_shifts=[-1])),
    ],
)
def test_multimodal_parameters(method, kw):
    with pytest.raises(RuntimeError):
        steps.multimodal_decomposition(sample(), sample(), method, **kw)


@pytest.mark.parametrize("bad", ["shifted", "shape", "constant", "units"])
def test_tcca_result_contract(monkeypatch, bad):
    x = sample()
    if bad == "shifted":
        with pytest.raises(RuntimeError, match="identical time"):
            steps.multimodal_decomposition(x, x.assign_coords(time=x.time + 1), "tCCA")
        return

    class Model:
        Wx = Wy = optimal_shift = None

        def __init__(self, N_components, **options):
            assert N_components == 2

        def fit(self, x, y):
            pass

        def transform(self, x, y):
            b = x.T * (0 if bad == "constant" else 1e-220)
            return x.T * 1e220, b[:-1] if bad == "shape" else b

    monkeypatch.setattr(import_module("cedalion.sigdecomp.multimodal.tcca"), "tCCA", Model)
    if bad == "units":
        result = steps.multimodal_decomposition(x, x, "tCCA")
        np.testing.assert_allclose(result["canonical_correlations"], [1, 1])
    else:
        with pytest.raises(RuntimeError):
            steps.multimodal_decomposition(x, x, "tCCA")


def test_spoc_target_and_decomposition_choice():
    for method in ("spoc", "CCA"):
        with pytest.raises(RuntimeError):
            steps.spoc_decomposition(sample(), xr.DataArray([1.0, 1.0], dims="time"), n_components=1, method=method)


@pytest.mark.parametrize("params", [dict(method="invalid"), dict(method="SBF_gaussians"), dict(alpha_spatial=-1)])
def test_reconstruction_parameters(params):
    with pytest.raises(RuntimeError):
        steps.reconstruct_image(None, None, **params)


def test_forward_coordinates_and_scale(tmp_path, monkeypatch):
    module = import_module("cedalion.dot.forward_model")
    calls = []

    class Model:
        unitinmm = 1

        def __init__(self, *args, **kwargs):
            pass

        def compute_fluence_mcx(self, path, **kwargs):
            calls.append(kwargs["nphoton"])

        def compute_fluence_nirfaster(self, path, **kwargs):
            calls.append(path)

    monkeypatch.setattr(module, "ForwardModel", Model)
    table = pd.DataFrame(dict(channel=["A", "A"], wavelength=[760.0, 850.0], source=["S", "S"], detector=["D", "D"]))
    head = SimpleNamespace(t_ijk2ras=xr.DataArray(np.eye(4)).pint.quantify("mm"))

    def run(data=table, **kw):
        return steps.run_forward_model(head, None, data, fluence_path=str(tmp_path), **kw)

    run(n_photons=123)
    run(method="NIRFASTER")
    assert calls == [123, str(tmp_path)]
    for invalid in (
        table.assign(wavelength=[1, 1]),
        table.assign(source=["S", "T"]),
        table.assign(wavelength=[760, np.inf]),
        table.assign(detector=["D", None]),
    ):
        with pytest.raises(RuntimeError):
            run(invalid)
    for kw in (dict(method="bad"), dict(unitinmm=2)):
        with pytest.raises(RuntimeError):
            run(**kw)
    Model.unitinmm = 2
    with pytest.raises(RuntimeError):
        run()
    assert len(calls) == 2


def test_unsupported_masks(monkeypatch):
    nib = pytest.importorskip("nibabel")
    for invalid in (object(), nib.Nifti1Image(np.ones((2, 3, 4, 1)), np.eye(4))):
        monkeypatch.setattr(nib, "load", lambda path: invalid)
        with pytest.raises(ValueError):
            steps._check_mask_grids(".", {"a": "m"})


@pytest.mark.parametrize(
    "change",
    [
        dict(channel="absent"),
        dict(channel=[]),
        dict(trial_type="unknown"),
        dict(onset=np.nan),
        dict(onset=-1),
        dict(duration=0),
        dict(duration=100),
    ],
)
def test_artifact_event_contract(change):
    row = dict(onset=1.0, duration=1.0, trial_type="spike", channel="C1")
    with pytest.raises(RuntimeError):
        steps.generate_synthetic_artifacts(sample(), mode="manual", timing=pd.DataFrame([{**row, **change}]))


def test_other_simulation_contracts():
    for args in (
        dict(artifact_types=["noise"]),
        dict(timing=[], mode="manual", other=True),
        dict(timing=[], mode="manual", scale=np.inf),
    ):
        with pytest.raises(RuntimeError):
            steps.generate_synthetic_artifacts(sample(), **args)
    surface = SimpleNamespace(nvertices=1, units=cedalion.units.s)
    for scale in (0, 1):
        with pytest.raises(RuntimeError):
            steps.generate_synthetic_hrf(surface, [0], spatial_scale_cm=scale)
    with pytest.raises(RuntimeError, match="Invalid epoch"):
        steps.extract_epoch_features(sample(), reltime_slices={"other": [1, 2]})
    with pytest.raises(RuntimeError, match="Unknown"):
        steps.create_glm_basis_function("bad")
    assert steps.create_glm_basis_function("gaussian_kernels", t_pre_s=1, t_post_s=5, t_delta_s=1, t_std_s=1)


def test_manual_landmarks_and_scan_types():
    head = SimpleNamespace(landmarks=sample().rename(channel="label"))
    for bad in (
        object(),
        sample(),
        xr.DataArray(np.ones((2, 3)), dims=["label", "pos"], coords={"label": ["C1", "C2"]}).pint.quantify("mm"),
    ):
        with pytest.raises(RuntimeError):
            steps.photogrammetry_coregistration(bad, head, method="fiducial_manual")
    with pytest.raises(RuntimeError):
        steps.photogrammetry_coregistration(sample(), head, method="colored_sticker")
