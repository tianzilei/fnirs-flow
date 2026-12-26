"""Boundary cases for the arrays and metadata exchanged with Cedalion."""

from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters.cedalion_contracts import (
    _artifacts,
    _fit,
    _forward,
    _hrf,
    _tissue,
    execute_method,
    scientific_view,
)


def test_method_inputs_are_unambiguous():
    pytest.importorskip("pandas")
    with pytest.raises(ValueError, match="Duplicate"):
        execute_method("fit_glm", None, {"data": 1}, {"data": 2})
    with pytest.raises(ValueError, match="ConcentrationImage"):
        execute_method("reconstruct_image", None, {"sensitivity_matrix": np.eye(2)}, {"recon_mode": "bad"})
    with pytest.raises(ValueError, match="Invalid inputs"):
        execute_method("reconstruct_image", None, None, {})
    with pytest.raises(ValueError, match="MSPoC or tCCA"):
        execute_method("multimodal_decomposition", None, np.eye(2), {"method": "bad"})
    params = {"timeseries": np.eye(2), "basis_functions": "basis"}
    result = execute_method("create_glm_design_matrix", dict, None, params)
    assert result["basis_functions"] == "basis"
    np.testing.assert_array_equal(result["timeseries"], params["timeseries"])


def test_fit_checks_time_rank_and_intervals():
    design = SimpleNamespace(common=SimpleNamespace(time=SimpleNamespace(values=np.arange(4))), regressors=["x"])
    data = SimpleNamespace(time=SimpleNamespace(values=np.arange(4) + 1), pint=SimpleNamespace(units="mM"))
    with pytest.raises(ValueError, match="identical time"):
        _fit(None, design, data)
    data.time = design.common.time
    fitted = SimpleNamespace(df_resid=0, model=SimpleNamespace(rank=1), params=[1.], resid=np.zeros(4),
                             rsquared=1., conf_int=lambda alpha: [[0., np.inf]])
    fits = SimpleNamespace(values=np.array([fitted]), dims=(), shape=(1,))

    def backend(design, data, max_jobs):
        assert max_jobs == 1
        return fits

    with pytest.raises(ValueError, match="positive residual"):
        _fit(backend, design, data)
    fitted.df_resid = 3
    with pytest.raises(ValueError, match="Nonfinite GLM"):
        _fit(backend, design, data)


def test_wrapped_segmentation_preserves_optical_labels():
    xr = pytest.importorskip("xarray")
    segments = xr.DataArray([[2], [1]], dims=["segmentation_type", "label"],
                            coords={"segmentation_type": ["gm", "wm"]})
    properties = np.array([[0., 0., 0., 1.], [0.1, 4., 0.75, 1.3], [0.2, 3., 0.5, 1.4]])
    result = _tissue(lambda masks, wavelengths: properties, SimpleNamespace(segmentation_masks=segments), [760])
    assert result["tissue_labels"] == ["background", "wm", "gm"]
    np.testing.assert_allclose(result["reduced_scattering_coefficient"], [0., 1., 1.5])


def test_invalid_synthetic_signals(monkeypatch):
    sim = pytest.importorskip("cedalion.sim.synthetic_hrf")
    import xarray as xr

    signal = xr.DataArray(np.arange(4.), dims="time", coords={"time": np.arange(4.)})
    with pytest.raises(ValueError, match="positive stimulus"):
        _hrf(lambda surface, seeds: None, None, [], signal, [], None)
    monkeypatch.setattr(sim, "build_synthetic_hrf_timeseries", lambda *args: signal * np.nan)
    with pytest.raises(ValueError, match="Invalid HRF"):
        _hrf(lambda surface, seeds: None, None, [], signal, [{"value": 1}], None)
    with pytest.raises(ValueError, match="positive artifact"):
        _artifacts(None, signal, n_artifacts=0)
    timing = [{"onset": 1., "duration": 1., "trial_type": "spike"}]
    with pytest.raises(ValueError, match="valid signal change"):
        _artifacts(lambda clean, *args, **kwargs: clean, signal, artifact_types=["spike"], timing=timing)
    with pytest.raises(ValueError, match="Unsupported Cedalion"):
        scientific_view(signal)


def test_forward_unit_voxel_and_bad_geometry(tmp_path, monkeypatch):
    io = pytest.importorskip("cedalion.io.forward_model")
    import xarray as xr

    transform = xr.DataArray(np.eye(4)).pint.quantify("mm")
    model = SimpleNamespace(head_model=SimpleNamespace(t_ijk2ras=transform),
                            compute_sensitivity=lambda *args: None)
    matrix = xr.DataArray(np.ones((1, 2, 1)), dims=("channel", "vertex", "wavelength"),
                          coords={"source": ("channel", ["S1"]), "detector": ("channel", ["D1"]),
                                  "wavelength": [760]}, attrs={"units": "mm"})
    direct = xr.DataArray(np.ones((2, 2, 1)), dims=("optode1", "optode2", "wavelength"),
                          coords={"optode1": ["S1", "D1"], "optode2": ["S1", "D1"], "wavelength": [760]})
    reader = SimpleNamespace(get_fluence_at_optodes=lambda: direct)
    monkeypatch.setattr(io, "load_Adot", lambda path: matrix)
    monkeypatch.setattr(io, "FluenceFile", lambda *args: nullcontext(reader))

    def forward(**kwargs):
        return _forward(lambda *args, **kw: model, model.head_model, {"optode_positions": []}, [], **kwargs)

    existing = tmp_path / "existing.h5"
    existing.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        forward(fluence_path=existing)
    assert existing.read_bytes() == b"keep"
    result = forward()
    assert result["voxel_volume_mm3"] == 1 and not result["voxel_integral_checked"]
    direct.values[0, 1, 0] = 0
    with pytest.raises(ValueError, match="source-detector fluence"):
        forward()
    matrix.values.fill(0)
    with pytest.raises(ValueError, match="No usable sensitivity"):
        forward()
    matrix.values.fill(-1)
    with pytest.raises(ValueError, match="nonnegative"):
        forward()
    model.head_model.t_ijk2ras = transform * 0
    with pytest.raises(ValueError, match="voxel volume"):
        forward()
