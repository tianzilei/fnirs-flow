"""NIRS-SPM interchange precision, sensor geometry, timing and vendor profiles."""

import json
import struct
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.io import loadmat, savemat
from scipy.linalg import hadamard

from fnirs_flow.acquisition import exports, registration, spatial
from fnirs_flow.acquisition._omm import omm_to_nirs_spm as omm
from fnirs_flow.acquisition.anatomy import label_channels
from fnirs_flow.acquisition.geometry import read_digitize
from fnirs_flow.acquisition.signals import OpticalSignal
from tests.test_nirs_spm_anatomy import _registration, reference_dir  # noqa: F401
from tests.test_spatial_registration import _geometry


@pytest.fixture
def hb():
    return OpticalSignal(
        np.array([[[30000, 20000]], [[-30000, -20000]], [[5000, -5000]]], dtype="i2"),
        np.array([0.0, 0.2, 0.4]),
        [{"channel_id": 1}],
        np.array([]),
        stage="concentration",
        unit="mol/L",
        metadata={"quantity": "delta_concentration", "species": ["HbO", "HbR"]},
    )


@pytest.mark.parametrize("formats", [["txt"], ["mat"]])
def test_hbt_adds_in_double_precision(hb, tmp_path, formats):
    out, meta = exports.write_nirs_spm(hb, tmp_path, formats=formats)
    assert json.loads(meta.read_text())["unit"] == "mol/L"
    if formats == ["txt"]:
        block = np.loadtxt(out)
        np.testing.assert_array_equal(block[:, 0], hb.time)
        total = block[:, -1]
    else:
        data = loadmat(out, simplify_cells=True)["nirs_data"]
        assert data["fs"] == 5
        total = data["tHbData"]
    np.testing.assert_array_equal(total, [50000, -50000, 0])
    with pytest.raises(FileExistsError):
        exports.write_nirs_spm(hb, tmp_path)


@pytest.mark.parametrize(
    "bad,error",
    [
        ({"time": np.array([0.0, 0.2, 0.6])}, "TIME"),
        ({"time": np.arange(3.0) * 1e-315}, "TIME"),
        ({"data": np.full((3, 1, 2), 1e308)}, "TOTAL"),
        ({"data": np.ones((3, 1, 3))}, "SPECIES"),
        ({"metadata": {"species": ["HbR", "HbO"], "quantity": "delta_concentration"}}, "SPECIES"),
        ({"data": np.full((3, 1, 2), 1j)}, "QUANTITY"),
        ({"data": np.full((3, 1, 2), np.nan)}, "QUANTITY"),
    ],
)
def test_invalid_hb_is_not_exported(hb, tmp_path, bad, error):
    with pytest.raises(ValueError, match=error):
        exports.write_nirs_spm(replace(hb, **bad), tmp_path)
    assert not list(tmp_path.iterdir())


def test_writer_contracts(hb, tmp_path):
    with pytest.raises(ValueError, match="INTENSITY_STAGE"):
        exports.write_snirf(hb, tmp_path / "x.snirf")
    with pytest.raises(ValueError, match="LENGTH_UNIT"):
        exports.write_snirf(
            replace(hb, stage="raw", wavelengths=np.array([780, 830])), tmp_path / "x.snirf", length_unit="cm"
        )
    with pytest.raises(ValueError, match="MAPPING_REQUIRED"):
        exports.write_nirs_spm(object(), tmp_path)
    with pytest.raises(ValueError, match="FORMAT"):
        exports.write_nirs_spm(hb, tmp_path, formats=[])
    txt = tmp_path / "positions.csv"
    txt.write_text("  \n")
    with pytest.raises(ValueError, match="DIGITIZE_EMPTY"):
        read_digitize(txt, format="text")


@pytest.mark.parametrize(
    "defect,error",
    [
        ("stage", "SUBJECT_FRAME"),
        ("unit", "UNIT_REQUIRED"),
        ("flat", "REFERENCE_RANK"),
        ("none", "REFERENCE_DATA"),
        ("channel", "CHANNEL_POSITION_MISSING"),
    ],
)
def test_reject_bad_subject_before_registration(tmp_path, defect, error):
    g = _geometry()
    if defect in ("stage", "unit"):
        g[defect] = "unknown"
    if defect == "flat":
        g["references"]["Cz"]["xyz_mm"][2] = 0
    if defect == "channel":
        g["channels"][0]["xyz_mm"] = None
    with pytest.raises(ValueError, match=error):
        registration.register_nfri(g, None if defect == "none" else tmp_path)


def test_no_positive_scale_when_axes_are_orthogonal_in_sample_space():
    h = hadamard(8).astype(float)
    with pytest.raises(ValueError, match="HORN_SCALE"):
        spatial.fit_horn(h[:, 1:4], h[:, 4:7])


def test_finite_atlas_and_nonblank_labels(reference_dir):  # noqa: F811
    def run(directory):
        return label_channels(_registration(), directory, atlases=["aal"], radius_mm=5)

    with pytest.raises(ValueError, match="REFERENCE_DATA"):
        run(None)
    table = next(reference_dir.rglob("XYZABLT.mat"))
    savemat(table.with_name("label_a.mat"), {"label_a": np.array(["A", "  "], dtype=object)})
    with pytest.raises(ValueError, match="LABEL_EMPTY"):
        run(reference_dir)
    savemat(table, {"XYZABLT": np.full((3, 7), np.nan)})
    with pytest.raises(ValueError, match="REFERENCE_TABLE"):
        run(reference_dir)


@pytest.mark.parametrize(
    "node,blob,why",
    [
        ({"kind": "String"}, struct.pack(">I", 123), "string length"),
        ({"kind": "Array", "rank": 1}, struct.pack(">I", 1000001), "array length"),
        ({"kind": "Unknown"}, b"", "Unsupported header type"),
        ({"kind": "String"}, struct.pack(">I", 0), "base header cluster"),
    ],
)
def test_malformed_vendor_header(node, blob, why):
    with pytest.raises(omm.UnsupportedOMM, match=why):
        omm._decode_header(blob, {"schema": {"0": node}, "schema_root": 0})


def test_reject_truncated_stream_and_bad_spectral_calibration():
    with pytest.raises(omm.UnsupportedOMM, match="complete raw"):
        omm._read_records(struct.pack(">dHhhI", 0.0, 10, 0, 0, 1), 0, 1)
    blob = struct.pack(">IIddd", 3, 1, 780.0, 805.0, 1000.0)
    with pytest.raises(omm.UnsupportedOMM, match="correction table"):
        omm._nominal_wavelengths(blob, 0, len(blob), 1)
    schema = json.loads(Path(omm.__file__).with_name("vendor_schema.json").read_text())
    schema["spectral_table_values"] = np.zeros(schema["spectral_table_shape"]).ravel().tolist()
    with pytest.raises(omm.UnsupportedOMM, match="spectral"):
        omm.hb_coefficients(schema)


def test_explicit_zero_and_later_reset():
    adc = np.array([[[0, 10, 10, 10]], [[0, 100, 100, 100]], [[0, 10, 10, 10]]])
    out, _ = omm.intensity_to_hb(adc, np.eye(3), reset_mask=np.array([1, 0, 1]))
    np.testing.assert_allclose(out[:, 0, :], [[0] * 3, [-1] * 3, [0] * 3], atol=1e-6)
