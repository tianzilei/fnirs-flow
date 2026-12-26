from hashlib import sha256

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.execution import dot_imaging as dot
from fnirs_flow.execution import research_files as arrays
from fnirs_flow.execution.spm_optical_sensitivity import spm_optical_sensitivity as compute
from tests.test_scientific_scale_contracts import _call


def model(root, *, s=(2.0, 4.0), d=(3.0, 5.0), center=(2.0, 0.0, 0.0), name="M1", **extra):
    params = dict(
        _project_dir=root,
        method="spm_precomputed_mmc",
        dcm_model_path="d.mat",
        position_path="p.mat",
        green_function_path="g.mat",
    )
    savemat(
        root / "d.mat",
        dict(DCM=dict(Y=dict(P=dict(wav=760.0, rois=1.0)), options=dict(rs=0.4), xY=dict(xyz=center, name=name))),
    )
    savemat(root / "p.mat", dict(R=dict(s=dict(label=1), d=dict(label=2, xyzH=[0.0, 0.0, 0.0]), ch_sd=[1, 1, 2])))
    savemat(root / "g.mat", dict(G=dict(s=s, d=d, xyz=[[0.0, 2.0], [0.0, 0.0], [0.0, 0.0]], **extra)))
    return params


@pytest.mark.parametrize("exponent", [-800, 0, 800])
def test_matlab_fluence_quotient_with_extreme_cancellation(tmp_path, exponent):
    unit = 2.0**exponent
    p = model(tmp_path, s=[unit, unit * 2], d=[unit, unit * 4])
    result = compute(p)["sensitivity_map"]["regions"][0]
    np.testing.assert_array_equal(result["node_indices"], [2])
    np.testing.assert_array_equal(result["sensitivity_values"] / unit, [[[8.0]]])


@pytest.mark.parametrize(
    "changes,code",
    [
        (dict(s=[-1.0, 2.0]), "dimensions"),
        (dict(s=[0.0, 1.0]), "fluence"),
        (dict(elem=[1, 2]), "mesh"),
        (dict(elem=[1, 2, 1, 3, 3]), "node"),
        (dict(center=[1.0, 0.0]), "coordinate"),
        (dict(center=[10.0, 0.0, 0.0]), "radius"),
        (dict(name=3), "name"),
        (dict(name=" "), "name"),
        (dict(s=[1.0e-300, 1.0e300], d=[1.0, 1.0e300]), "non-finite|range"),
    ],
)
def test_bad_fluence_cannot_be_published(tmp_path, changes, code):
    with pytest.raises(ValueError, match=code):
        compute(model(tmp_path, **changes))


def test_spm_files_required(tmp_path):
    with pytest.raises(ValueError, match="method"):
        compute({})
    p = model(tmp_path)
    with pytest.raises(ValueError, match="MAT"):
        compute(dict(p, dcm_model_path="d.csv"))
    with pytest.raises(ValueError, match="missing"):
        compute(dict(p, dcm_model_path="g.mat"))


def test_dot_rejects_unmeasurable_channels_and_unrepresentable_solution():
    raw = dict(source_fluence=[[0.0, 0.0]], detector_fluence=[[1.0, 1.0]], reciprocal_fluence=[[1.0, 1.0]])
    with pytest.raises(ValueError, match="positive finite"):
        dot.adjoint_sensitivity(_call("dot", raw, voxel_volume_mm3=1.0))
    first = dict(
        wavelength_nm=760.0,
        absorption_per_mm=[[1.0e300]],
        source_indices=[1],
        sample_grid=[1, 10.0, 0],
        alignment_sha256="same",
        mni_mm=[[1.0, 2.0, 3.0]],
        summed_mm=[1.0],
    )
    second = dict(first, wavelength_nm=850.0)
    with pytest.raises(ValueError, match="numeric range"):
        dot.unmix(
            _call(
                "unmix",
                first,
                second_image=second,
                wavelengths_nm=[760.0, 850.0],
                extinction_per_mm_molar=np.eye(2) * 1.0e-30,
            )
        )


def test_array_descriptors_are_pinned_and_validated_before_use(tmp_path, monkeypatch):
    def load(path, root=tmp_path):
        data = dict(array_file=path.name, sha256=sha256(path.read_bytes()).hexdigest())
        return arrays.load_research_parameters(dict(_project_dir=root, observations=data))["observations"]

    file = tmp_path / "data.npy"
    m = np.asfortranarray(np.arange(12.0).reshape(3, 4))
    for version in [(1, 0), (2, 0), (3, 0)]:
        with file.open("wb") as stream:
            np.lib.format.write_array(stream, m, version=version)
        if version == (3, 0):
            with pytest.raises(ValueError, match="format"):
                load(file)
        else:
            np.testing.assert_array_equal(load(file), m)
    with pytest.raises(ValueError, match="relative"):
        load(file, None)
    file = tmp_path / "input.json"
    for content in ["3", "[1,NaN]", '{"a":1e900}']:
        file.write_text(content)
        with pytest.raises(ValueError, match="array|finite"):
            load(file)
    monkeypatch.setattr(arrays, "_MAX_BYTES", 1)
    with pytest.raises(ValueError, match="limit"):
        load(file)
