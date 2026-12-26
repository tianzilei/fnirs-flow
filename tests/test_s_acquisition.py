"""Small binary records exercise the full converter, clock, channel and reset semantics."""

import hashlib
import json
import struct
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.acquisition import matlab_nirs, spatial
from fnirs_flow.acquisition._omm import omm_to_nirs_spm as omm
from fnirs_flow.acquisition._omm import read_inf as inf
from tests.test_spatial_registration import _geometry
from tests.test_vendor_stream_integrity import _header


def one_channel():
    schema = json.loads(Path(omm.__file__).with_name("vendor_schema.json").read_text())
    parameters = dict(
        zip((f"k{i}" for i in range(1, 7)), [-1.4887, 0.597, 1.4847, 1.8545, -0.2394, -1.0947], strict=True)
    )
    parameters.update({"Version": 11.0, "Transmit": 1, "Recieve": 2, "Distance Coefficient": 1.0, "Fiber Pair": 1})

    def emit(i):
        item = schema["schema"][str(i)]
        kind, label = item["kind"], item["label"]
        if kind == "String":
            return bytes(4)
        if kind == "Cluster":
            return b"".join(map(emit, item["children"]))
        if kind == "Array":
            if label != "Logical Channel":
                return bytes(4 * item["rank"])
            return struct.pack(">I", 1) + emit(item["children"][0])
        return struct.pack(">" + omm._FORMATS[kind], parameters.get(label, int(i == 60)))

    return emit(schema["schema_root"])


def test_complete_omm_quantization_and_record_clock(tmp_path):
    table = struct.pack(">II", 3, 8) + np.repeat([780.0, 805.0, 830.0], 8).astype(">f8").tobytes()
    records = b"".join(
        struct.pack(">dHhhIhhhh", i * 0.051, flag, 0, 0, 1, 0, v, v, v)
        for i, (v, flag) in enumerate([(100, 10), (10, 320), (10, 2), (1, 0), (0, 0)])
    )
    file = tmp_path / "one.omm"
    file.write_bytes(one_channel() + table + records)
    out = omm.convert_omm(file)
    np.testing.assert_array_equal(out.numeric_table[:, :2], [[0, 0], [0.051, 1], [0.102, 0], [0.153, 0], [0.204, 0]])
    assert out.nirs_data["fs"] == pytest.approx(1000 / 51)
    coeff = np.linalg.pinv([[0.736, 1.105], [0.8973, 0.8146], [1.0507, 0.7804]]) @ np.ones(3)
    expected = np.outer([0, 1, 0, 1, 1], [*coeff, coeff.sum()])
    np.testing.assert_allclose(out.numeric_table[:, 4:], expected, rtol=0, atol=1e-6)
    for i, key in enumerate(("oxyData", "dxyData", "tHbData")):
        np.testing.assert_array_equal(out.nirs_data[key][:, 0], out.numeric_table[:, 4 + i])
    assert out.metadata["source_sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert out.metadata["channel_transmit_receive"] == [[1, 2]]
    assert out.metadata["task_sample_indices"] == [1]
    assert out.metadata["nonpositive_signal_count"] == 3
    assert out.metadata["zero_reset_sample_indices"] == [0, 2]
    np.testing.assert_array_equal(out.zero_reset, [True, False, True, False, False])
    file.write_bytes(b"\x01")
    with pytest.raises(omm.UnsupportedOMM, match="Cannot decode"):
        omm.convert_omm(file)


@pytest.mark.parametrize("version,size", [(11.0, 11515545), (5.01, 24)])
def test_unknown_inf_type_fails_before_emitting_segments(tmp_path, version, size):
    p, s = _header(tmp_path, version, size=size)
    descriptor = json.loads(s.read_text())
    del descriptor["types"]["3"]
    s.write_text(json.dumps(descriptor))
    with pytest.raises(inf.UnsupportedINF, match="Invalid typed INF"):
        inf.read_inf(p, s, s)


def test_bad_trigger_sidecar_keeps_measured_protocol(tmp_path):
    path = tmp_path / "raw.mat"
    path.with_suffix(".evt").write_text("0 broken")
    with pytest.warns(RuntimeWarning, match="invalid_trigger_table"):
        events, issues = matlab_nirs._events(path, np.array([3.0, 4.0, 5.0]), [(1, 7)])
    assert issues == ["invalid_trigger_table:raw.evt"]
    assert events[0]["onset"] == 1 and events[0]["protocol_type"] == 7


def test_registration_rejects_missing_pairs_and_transforms(tmp_path):
    path = tmp_path / "transform.mat"
    savemat(path, {"Affine": np.eye(4)})
    with pytest.raises(ValueError, match="SPM_NORMALIZATION_FIELDS"):
        spatial.load_mri_normalization(path)
    geo = _geometry()
    geo["channels"][0]["source_id"] = "absent"
    refs = {k: v["xyz_mm"] for k, v in geo["references"].items()}
    with pytest.raises(ValueError, match="MRI_OPTODE_MAPPING_MISSING"):
        spatial.register_mri(geo, refs, np.eye(4), "", template_id="fixture")
    with pytest.raises(ValueError, match="MNI_OPTODE_MAPPING_MISSING"):
        spatial.register_mni(geo["channels"], input_stage="mni_head", template_id="fixture", optodes=geo["optodes"])
