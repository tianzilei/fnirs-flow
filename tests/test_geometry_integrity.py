"""Coordinate interchange must preserve channel identity, physical units and sample order."""

import csv
import json

import numpy as np
import pytest
from scipy.io import loadmat, savemat

from fnirs_flow.acquisition import geometry as geo
from fnirs_flow.acquisition import spatial as sp

PAIR = [{"channel_id": 42, "source_id": "S1", "detector_id": "D1"}]


@pytest.mark.parametrize("content,error", [
    ("", "EMPTY"), ("-1", "COUNT"), ("1\n1 2", "RECORD"), ("1\n1 nan 0", "INVALID"), ("0", "EMPTY"),
])
def test_pos_invalid(tmp_path, content, error):
    pos = tmp_path / "points.pos"
    pos.write_text(content)
    with pytest.raises(ValueError, match=error):
        geo.read_digitize(pos)


def test_pos_unlabeled_and_mixed_records(tmp_path):
    pos = tmp_path / "head.pos"
    pos.write_text("2\n1 2 3\nNAS 2 3 4 0 0 0\n")
    data = geo.read_digitize(pos)
    assert [r["role"] for r in data["points"]] == ["headshape", "reference"]
    assert data["points"][0]["xyz_mm"] == [10, 20, 30]
    with pytest.raises(ValueError, match="FORMAT"):
        geo.read_digitize(pos, format="untyped")
    with pytest.raises(ValueError, match="FRAME"):
        geo.read_digitize(pos, source_frame="other")


@pytest.mark.parametrize("record,error", [
    ({"Channel": {"Name": "S1D1", "Type": "NIRS", "Loc": np.ones((2, 3))}}, "AMBIGUOUS"),
    ({"Channel": {"Name": "unknown", "Type": "NIRS", "Loc": np.ones((3, 2))}}, "CHANNEL_NAME"),
    ({"HeadPoints": [3, 5]}, "HEADPOINTS_FORMAT"),
    ({"HeadPoints": {"Loc": np.ones((2, 3))}}, "HEADPOINTS_FORMAT"),
])
def test_malformed_mat_is_not_reshaped(tmp_path, record, error):
    path = tmp_path / "probe.mat"
    savemat(path, record)
    with pytest.raises(ValueError, match=error):
        geo.read_digitize(path)


def test_headpoint_roles_and_native_units(tmp_path):
    path = tmp_path / "probe.mat"
    savemat(path, {
        "Channel": {"Loc": [], "Name": "empty"},
        "HeadPoints": {"Loc": np.eye(3) * .01, "Label": np.array(["LPA", "B", "C"], dtype=object),
                       "Type": np.array(["CARDINAL", "HPI", "EXTRA"], dtype=object)},
        "SCS": [],
    })
    points = geo.read_digitize(path)["points"]
    assert [p["role"] for p in points] == ["reference", "hpi", "headshape"]
    np.testing.assert_allclose([p["xyz_mm"] for p in points], np.eye(3) * 10)


def test_digitized_positions_table_and_nfri_exchange(tmp_path):
    path, mapping, table = (tmp_path / f for f in ("points.csv", "mapping.csv", "distances.csv"))
    path.write_text("label,x,y,z\nA,0,0,0\nB,3,4,0\nCH42,0,1,0\nNAS,1,2,3\n")
    with pytest.raises(ValueError, match="UNIT_REQUIRED"):
        geo.read_digitize(path)
    data = geo.read_digitize(path, source_unit="cm", source_frame="device")
    mapping.write_text("label,optode_id\nA,S1\nB,D1\n")
    table.write_text("channel_id,distance_mm\n42,49\n")
    args = dict(point_mapping_path=mapping, distance_source="table", distance_table_path=table,
                channel_position_method="digitized", fiducial_convention="anatomical")
    geometry = geo.build_geometry(PAIR, data, **args)
    row = geometry["channels"][0]
    assert (row["distance_mm"], row["measured_distance_mm"]) == (49, 50)
    assert row["xyz_mm"] == [0., 10., 0.]
    assert geo.export_nfri_inputs(geometry, tmp_path) == [{"export_label": "CH01", "channel_id": 42}]
    with (tmp_path / "others.csv").open() as stream:
        assert list(csv.reader(stream))[-1] == ["CH01", "0.0", "10.0", "0.0"]
    with pytest.raises(FileExistsError):
        geo.export_nfri_inputs(geometry, tmp_path)
    table.write_text("channel_id,distance_mm\n42,49\n42,50\n")
    with pytest.raises(ValueError, match="DUPLICATE"):
        geo.build_geometry(PAIR, data, **args)
    mapping.write_text("label,optode_id\nA,S1\nA,D1\n")
    with pytest.raises(ValueError, match="POINT_MAPPING"):
        geo.build_geometry(PAIR, data, **args)


@pytest.mark.parametrize("options,error", [
    ({"distance_source": "other"}, "DISTANCE_SOURCE"), ({"channel_position_method": "max"}, "METHOD"),
    ({"points": {"source_frame": "mni"}}, "SUBJECT_FRAME"), ({"points": {"unit": "cm"}}, "UNIT"),
    ({"channel_position_method": "digitized"}, "POSITION_MISSING"),
])
def test_physical_geometry_contract(options, error):
    with pytest.raises(ValueError, match=error):
        geo.build_geometry(PAIR, distance_mm=30, **options)


def test_ambiguous_or_missing_positions(tmp_path):
    point = {"label": "CH42", "role": "sensor", "xyz_mm": [1., 0., 5.]}
    data = {"points": [point, point], "source_frame": "device"}
    with pytest.raises(ValueError, match="DUPLICATE_CHANNEL"):
        geo.build_geometry(PAIR, data)
    point["label"] = "NAS"
    with pytest.raises(ValueError, match="CONVENTION"):
        geo.build_geometry(PAIR, data)
    point["xyz_mm"] = [1.]
    with pytest.raises(ValueError, match="INVALID"):
        geo.build_geometry(PAIR, data)
    with pytest.raises(ValueError, match="CHANNEL_IDS"):
        geo.build_geometry(PAIR * 2, distance_mm=30)
    with pytest.raises(ValueError, match="POSITION_MISSING"):
        geo.export_nfri_inputs(geo.build_geometry(PAIR, distance_mm=30), tmp_path)


@pytest.mark.parametrize("waves,values", [
    ([], 6), ([760, 760], 6), ([760, np.inf], 6), ([[760]], 6), ([0], 6), ([760], [[6]]),
    ([760], 0), ([760], [5, 6]), ([760], np.nan),
])
def test_pathlength_axis_and_values(waves, values):
    with pytest.raises(ValueError, match="PATH_FACTOR"):
        geo.pathlength_factors(waves, values=values, source="phantom")


def test_pathlength_source():
    with pytest.raises(ValueError, match="UNSUPPORTED"):
        geo.pathlength_factors([760], mode="auto", source="phantom")
    assert geo.pathlength_factors([760, 850], values=6, source="phantom")["values"] == [6, 6]


@pytest.mark.parametrize("content,error", [
    ("", "EMPTY"), ("channel_id,x,y,z\n", "EMPTY"), ("channel_id,x,y\n42,1,2", "COLUMNS"),
    ("channel_id,x,y,z\n42,1,2,3\n42,4,5,6", "CHANNEL_IDS"), ("1 2", "COORDINATES"),
    ("1 nan 3", "COORDINATES"), ("label,x,y,z\n,1,2,3", "DUPLICATE"),
    ("channel_id,x,x,y,z\n42,9,1,2,3", "COLUMNS"),
    ("channel_id,x,y,z,template_id\n42,1,2,3,a\n43,4,5,6,b", "IDENTITY_CONFLICT"),
    ("label,x,y,z,coordinate_stage\nS1,1,2,3,mni_head\nD1,4,5,6,mni_cortex", "IDENTITY_CONFLICT"),
])
def test_invalid_mni_rows(tmp_path, content, error):
    path = tmp_path / "input.csv"
    path.write_text(content)
    with pytest.raises(ValueError, match=error):
        sp.load_mni_coordinates(path, input_unit="mm", mapping=PAIR)


def test_csv_optode_identity_and_mean(tmp_path):
    path = tmp_path / "head.csv"
    path.write_text("optode_id,x,y,z,template_id\nD1,6,4,2,atlas\nS1,0,0,0,atlas")
    with pytest.raises(ValueError, match="MAPPING_REQUIRED"):
        sp.load_mni_coordinates(path, input_unit="mm")
    doc = sp.load_mni_coordinates(path, input_unit="mm", mapping=PAIR)
    assert doc["template_id"] == "atlas"
    assert "stage" not in doc
    payload = dict(input_stage="mni_head", template_id="atlas", optodes=doc["optodes"])
    result = sp.register_mni(doc["channels"], **payload, project_to_cortex=False)
    assert result["channels"][0]["head_mni_mm"] == [3, 2, 1]
    with pytest.raises(ValueError, match="REFERENCE_DATA"):
        sp.register_mni(PAIR, **payload)
    with pytest.raises(ValueError, match="IDENTITY"):
        sp.register_mni(PAIR, input_stage="unknown", template_id="")
    assert "xyz_mm" not in PAIR[0]


def test_json_coordinates_and_metadata_validation(tmp_path):
    path = tmp_path / "in.json"
    for document, error in [({"unit": "m"}, "UNIT_REQUIRED"), ({"unit": "mm"}, "EMPTY")]:
        path.write_text(json.dumps(document))
        with pytest.raises(ValueError, match=error):
            sp.load_mni_coordinates(path)
    result = sp.register_mni([{"channel_id": np.int32(42), "xyz_mm": [2, 3, 4]}],
                             input_stage="mni_cortex", template_id="atlas")
    for invalid in ([], ["csv", "csv"], ["other"]):
        with pytest.raises(ValueError, match="EXPORT_FORMATS"):
            sp.write_registration(result, tmp_path, formats=invalid)
    with pytest.raises(ValueError, match="EXPORT_STAGE"):
        sp.write_registration({}, tmp_path)
    with pytest.raises(TypeError, match="metadata"):
        sp.write_registration(dict(result, metadata=object()), tmp_path)
    sp.write_registration(dict(result, matrix=np.eye(4), count=np.int64(1)), tmp_path)
    reloaded = sp.load_mni_coordinates(tmp_path / "registration.json")
    assert reloaded["count"] == 1 and reloaded["matrix"] == np.eye(4).tolist()
    preproc = loadmat(tmp_path / "registration.mat", simplify_cells=True)["preproc_info"]
    np.testing.assert_equal(preproc["ch_MNI_mm"], [2, 3, 4, 1])


def test_correspondence_and_affine_conventions(tmp_path):
    data = np.tile(np.eye(3), (3, 1))
    for method, reason in [("unknown", "MODE"), ("nirsspm_permute", "LIMIT")]:
        with pytest.raises(ValueError, match=reason):
            sp.fit_horn(data, data, correspondence=method)
    with pytest.raises(ValueError, match="SUBJECT_IDENTITY"):
        sp.register_mri({}, {}, np.eye(4), "", template_id="atlas")
    with pytest.raises(ValueError, match="FORMAT"):
        sp.load_mri_normalization(tmp_path / "unknown.csv")
    path = tmp_path / "sn.mat"
    vf = np.diag([2., 2., 2., 1.])
    savemat(path, {"Affine": np.eye(4), "VF": {"mat": vf}, "VG": [{"mat": np.eye(4)}, {"mat": vf}]})
    matrix, _ = sp.load_mri_normalization(path)
    np.testing.assert_equal(matrix, np.linalg.inv(vf))
