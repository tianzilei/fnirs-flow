"""Optical forward model, inverse scaling and shared source checks."""
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import dot_imaging as dot
from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.scientific_inputs import ScientificInputs


def run(fn, data, **kwargs):
    return fn(ScientificInputs.bind(fn.__name__, OperationContext(None, data, kwargs)))


META = dict(channel_names=["a", "b"], brain_mask=[True, True], mni_mm=[[1, 2, 3], [0, 0, 0]], wavelength_nm=760.)
MODEL = dict(**META, sensitivity_mm=[[2., 1.], [1., 2.]], covered=[True, True])
REG = dict(lambda1=.1, lambda2_brain=.02)
INVERSE = dict(**META, inverse_per_mm=np.eye(2), covered=[True, True], summed_mm=[1., 1.])
RECORD = dict(channel_names=["a", "b"], alignment_id="run-01")
IMAGE = dict(source_indices=[0, 1], mni_mm=META["mni_mm"], absorption_per_mm=np.eye(2),
             summed_mm=[1., 2.], alignment_sha256="shared", sample_grid=[2], wavelength_nm=760.)
SPECTRA = dict(wavelengths_nm=[760., 850.], extinction_per_mm_molar=np.eye(2))
BRAIN = dict(**IMAGE, hbo=np.eye(2), unit="M", activation=[1., 2.])
ATLAS = dict(chromophore="hbo", parcel_labels=["x", "x"], weighting="sensitivity")


@pytest.mark.parametrize("scale", [1e-200, 1., 1e200])
def test_dot_inverse_uses_original_physical_units(scale):
    a = np.asarray(MODEL["sensitivity_mm"])
    fluence = dict(**META, source_fluence=a * scale, detector_fluence=np.full_like(a, scale),
                    reciprocal_fluence=np.full_like(a, scale))
    model = run(dot.adjoint_sensitivity, fluence, voxel_volume_mm3=1.)
    np.testing.assert_allclose(model["sensitivity_mm"] / scale, a)
    result = run(dot.spatial_inverse, dict(**model, covered=[True, True]), **REG)
    expected = np.linalg.lstsq(np.vstack([a, .1 * 3 * np.eye(2)]), np.vstack([np.eye(2), np.zeros((2, 2))]),
                               rcond=None)[0]
    np.testing.assert_allclose(result["inverse_per_mm"] * scale, expected, rtol=1e-12)


def test_unmix_matches_source_ids_instead_of_row_order():
    second = dict(IMAGE, wavelength_nm=850., source_indices=[1, 0], mni_mm=META["mni_mm"][::-1])
    result = run(dot.unmix, IMAGE, second_image=second, **SPECTRA)
    np.testing.assert_array_equal(result["hbr"], np.eye(2)[::-1])
    parcel = run(dot.parcels, dict(BRAIN, summed_mm=[1e308, 1e308]), **ATLAS)
    np.testing.assert_allclose(parcel["haemoglobin"], [[.5, .5]])


@pytest.mark.parametrize("change", [
    dict(absorption_per_mm=[1, 2]), dict(absorption_per_mm=np.ones((2, 3))), dict(source_indices=[0, 0]),
    dict(source_indices=[-1, 0]), dict(mni_mm=[[1, 2, 3]]), dict(mni_mm=np.zeros((2, 3))),
    dict(summed_mm=[1.]), dict(summed_mm=[0., 1.]), dict(alignment_sha256="other"),
])
def test_different_sources_cannot_silently_broadcast(change):
    with pytest.raises(ValueError):
        run(dot.unmix, IMAGE, second_image=dict(IMAGE, wavelength_nm=850., **change), **SPECTRA)


@pytest.mark.parametrize("fn,data,kwargs", [
    (dot.reachability, [], {}),
    (dot.reachability, dict(MODEL, sensitivity_mm=np.zeros((2, 2))), {}),
    (dot.reachability, dict(MODEL, channel_names=["a", "a"]), {}),
    (dot.reachability, dict(MODEL, brain_mask=[0, 1]), {}),
    (dot.reachability, dict(MODEL, mni_mm=np.ones((2, 1))), {}),
    (dot.reachability, MODEL, dict(minimum_sensitivity_mm=-1)),
    (dot.spatial_inverse, dict(MODEL, covered=[0, 1]), REG),
    (dot.spatial_inverse, MODEL, dict(REG, lambda1=1e300)),
    (dot.reconstruct, np.eye(2), {}),
    (dot.reconstruct, np.eye(2), dict(RECORD, inverse=INVERSE, alignment_id=" ")),
    (dot.reconstruct, np.eye(2), dict(RECORD, inverse=dict(INVERSE, covered=[False, False]))),
    (dot.reconstruct, np.eye(2), dict(RECORD, inverse=dict(INVERSE, summed_mm=[1., 0.]))),
    (dot.unmix, IMAGE, SPECTRA),
    (dot.unmix, IMAGE, dict(SPECTRA, second_image=dict(IMAGE, wavelength_nm=850.), extinction_per_mm_molar=[[1]])),
    (dot.parcels, BRAIN, dict(ATLAS, parcel_labels=["x"])),
    (dot.parcels, BRAIN, dict(ATLAS, chromophore="total")),
    (dot.parcels, BRAIN, dict(ATLAS, weighting="unknown")),
    (dot.parcels, BRAIN, dict(ATLAS, parcel_labels=["", ""])),
    (dot.parcels, dict(BRAIN, summed_mm=[1.]), ATLAS),
    (dot.localization_error, BRAIN, dict(true_peak_mm=[1, 2])),
    (dot.activation_map, BRAIN, {}),
    (dot.activation_map, BRAIN, dict(chromophore="hbo", sample_contrast=[0., 0.])),
    (dot.spatial_priors, BRAIN, {}),
    (dot.spatial_priors, BRAIN, dict(region_sources={"x": [True]})),
    (dot.spatial_priors, BRAIN, dict(region_sources={"x": [1], "y": [1]})),
])
def test_invalid_optical_inputs_do_not_produce_maps(fn, data, kwargs):
    with pytest.raises(ValueError):
        run(fn, data, **kwargs)


def test_reconstruct_rejects_bad_od_channel():
    raw = SimpleNamespace(ch_names=["a", "b"], get_data=lambda: np.eye(2), first_samp=0,
                          get_channel_types=lambda: ["fnirs_od", "fnirs_od"], info={"sfreq": 5., "bads": ["a"]})
    with pytest.raises(ValueError, match="good OD"):
        run(dot.reconstruct, raw, inverse=INVERSE)
