"""Test live typed port binding, source identity, anatomical coordinates and projection preconditions."""

import json
from hashlib import sha256

import numpy as np
import pytest

from fnirs_flow.execution import acquisition_handlers as h
from fnirs_flow.execution.operation_contracts import OperationContext


def context(**p):
    return OperationContext(None, None, p)


def direct(labels, **kw):
    points = [dict(role="reference", label="Cz", xyz_mm=[2, 7, 8])]
    points.extend(dict(role="probe", label=s, xyz_mm=[2 * i, 4, 6]) for i, s in enumerate(labels))
    p = dict(
        method="direct_mni",
        mni_input_stage="mni_cortex",
        template_id="mni152",
        _inputs=dict(points=dict(source_frame="mni", unit="mm", points=points, source_sha256="f" * 64)),
    )
    p.update(kw)
    return context(**p)


@pytest.mark.parametrize(
    "handle,field,key", [("haemoglobin", "parcels", "hb_data"), ("connectivity_matrix", "node_names", "input_data")]
)
def test_whole_result(handle, field, key):
    item = {field: ["A", "B"], handle: np.ones((2, 2))}
    e = dict(source="a", target="b", source_handle=handle, target_handle=key)
    assert h.edge_inputs("b", [{}, e], {"a": item})[key] is item
    with pytest.raises(ValueError, match="INPUT_AMBIGUOUS"):
        h.edge_inputs("b", [e, e], {"a": item})
    with pytest.raises(ValueError, match="INPUT_UNAVAILABLE"):
        h.edge_inputs("b", [e], {})
    with pytest.raises(ValueError, match="OUTPUT_UNAVAILABLE"):
        h.edge_inputs("b", [e], {"a": {}}, strict_sources={"a"})


def test_old_edges():
    e = dict(source="a", target="b", source_handle="data_manifest", target_handle="raw_data")
    assert h.edge_inputs("b", [e], {"a": {"data_manifest": "index"}}, legacy_discovery_raw={"a": "name"}) == dict(
        raw_data="name"
    )
    assert h._input(context(_inputs={"x": {"x": 1}}), "x") == 1
    with pytest.raises(ValueError):
        h._input(context(), "x")


def test_files(tmp_path):
    c = direct(["ch12", "CH3"], _outdir=tmp_path, export_formats=["json"])
    c.adapter = h.AcquisitionAdapter(tmp_path)
    report = h.nirs_spm_spatial_registration_projection(c)
    reg = report["projected_mni_channels"]
    assert [r["channel_id"] for r in reg["channels"]] == [12, 3]
    assert reg["channels"][1]["cortex_mni_mm"] == [2.0, 4.0, 6.0]
    assert reg["source_sha256"] == "f" * 64 and reg["cortical_projection_applied"] is False
    for item in c.adapter.artifacts.all():
        assert item.sha256 == sha256((tmp_path / item.path).read_bytes()).hexdigest()
    f = tmp_path / "input.json"
    f.write_text(json.dumps(reg))
    ctx = direct([], mni_path=f.name, _base_dir=tmp_path, _inputs={})
    assert h._spatial_registration_result(ctx)["source_sha256"] == sha256(f.read_bytes()).hexdigest()
    for field, value in [("template_id", "icbm"), ("mni_input_stage", "mni_head")]:
        with pytest.raises(ValueError, match="IDENTITY_CONFLICT"):
            h._spatial_registration_result(context(**{**ctx.parameters, field: value}))


def test_optodes():
    ctx = direct(["S1", "D1"], mni_input_stage="mni_head", project_to_cortex=False)
    with pytest.raises(ValueError, match="mapping"):
        h._spatial_registration_result(ctx)
    ctx.parameters["_inputs"]["mapping"] = [dict(channel_id=34, source_id="S1", detector_id="D1")]
    row = h._spatial_registration_result(ctx)["channels"][0]
    assert row["channel_id"] == 34 and row["head_mni_mm"] == [1.0, 4.0, 6.0]


@pytest.mark.parametrize(
    "label,p,err",
    [
        (["S1", "CH3"], {}, "KIND_AMBIGUOUS"),
        (["S1", "S1"], {}, "OPTODE_DUPLICATE"),
        (["CH1"], {"mni_path": "doc.json"}, "INPUT_AMBIGUOUS"),
        (
            [],
            {"method": "nfri_without_mri", "geometry_path": "doc.json", "_inputs": {"geometry": {}}},
            "GEOMETRY_AMBIGUOUS",
        ),
        ([], {"method": "mri_with_transform"}, "MRI_INPUTS_REQUIRED"),
        ([], {"method": "none"}, "METHOD_UNAVAILABLE"),
        ([], {"_inputs": {"points": {"source_frame": "mri", "unit": "mm"}}}, "POINT_FRAME_REQUIRED"),
    ],
)
def test_invalid(label, p, err):
    with pytest.raises(ValueError, match=err):
        h._spatial_registration_result(direct(label, **p))


@pytest.mark.parametrize(
    "pars,error",
    [
        ({"project_to_cortex": False}, "PROJECTION_REQUIRED"),
        ({"max_registration_rms_mm": float("inf")}, "MAX_REGISTRATION_RMS_MM"),
        ({"max_registration_rms_mm": 0}, "MAX_REGISTRATION_RMS_MM"),
        ({"max_registration_rms_mm": 2}, "FIT_OUTSIDE_TOLERANCE"),
        ({"atlases": ["AAL"], "template_id": "unknown"}, "ANATOMY_TEMPLATE_REQUIRED"),
    ],
)
def test_fit(pars, error):
    with pytest.raises(ValueError, match=error):
        h.nirs_spm_spatial_registration_projection(direct(["CH1"], **pars))


def test_mri_docs(tmp_path):
    src = tmp_path / "mri.json"
    src.write_text('{"unit":"m","frame":"mri_world"}')
    with pytest.raises(ValueError, match="CONVENTION"):
        h._spatial_registration_result(
            context(method="mri_with_transform", normalization_path="tfm", mri_reference_path=str(src))
        )
    with pytest.raises(ValueError, match="INPUT_AMBIGUOUS"):
        h.nirs_spm_anatomical_labeling(context(registration_path="x", _inputs=dict(registration={})))
    with pytest.raises(ValueError, match="EXPORT_AMBIGUOUS"):
        h.write_nirs_spm(context(_inputs=dict(haemoglobin={}, concentration={})))
    with pytest.raises(ValueError, match="FILENAME_INVALID"):
        h.write_snirf(context(filename="../raw.snirf"))
    assert h._summary(dict(x=np.float64(np.inf), y=np.array([1.0, np.nan]), z=src)) == dict(
        x=None, y=[1.0, None], z="mri.json"
    )
