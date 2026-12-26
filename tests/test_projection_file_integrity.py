"""Coordinates must retain their channel, stage, axes and distance units."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters import localization_import as loc
from fnirs_flow.adapters import nirsspm_projection as proj

load = loc.import_projection_coordinate_csv
project = proj.run_nirsspm_surface_projection_csv


def test_round_up_and_stable_vertex_ties():
    # MATLAB round(250 * .05) selects 13 vertices. Only the 13th is on axis.
    ring = np.tile([[0, 2, 0], [0, -2, 0]], (6, 1))
    mesh = np.vstack([ring, [3, 0, 0], np.tile([4, 0, 0], (237, 1))])
    np.testing.assert_equal(proj.projection_bs(mesh, [0, 0, 0]), [3, 0, 0])
    np.testing.assert_equal(proj.projection_bs([[1, 2, 3]], [1, 2, 3]), [1, 2, 3])
    mesh = np.array([[1, 0, 0], [0, 1, 0], [-1, 0, 0], [0, -1, 0]])
    np.testing.assert_equal(proj.back_projection(mesh, [0, 0, 0]), [0, 1 / 3, 0])


@pytest.mark.parametrize(
    "surface,point",
    [([], [0] * 3), ([[0] * 3], [np.inf] * 3), ([[np.nan] * 3], [0] * 3), ([[0] * 3], [1e290] * 3), ([[0] * 3], [1])],
)
def test_invalid_vertices_are_not_ranked(surface, point):
    with pytest.raises(ValueError):
        proj.back_projection(surface, point)


def test_projection_fail_fast_on_bad_input(monkeypatch):
    # Cap the radius search even when testing an older implementation.
    original = np.sum

    def finite_sum(*args, **kwargs):
        result = original(*args, **kwargs)
        assert np.isfinite(result).all()
        return result

    monkeypatch.setattr(np, "sum", finite_sum)
    with pytest.raises(ValueError):
        proj.projection_bs([[1, 2, 3]], [np.nan, 0, 1])
    monkeypatch.undo()
    with pytest.raises(ValueError):
        proj.projection_bs([[1e300] * 3], [0] * 3)


@pytest.mark.parametrize("reader", [load, project])
@pytest.mark.parametrize(
    "data",
    [
        "",
        "x,y,z\n",
        "a,b,c\n1,2,3\n",
        "head_x,head_y,head_z,mni_x,mni_y,mni_z\nnan,,0,inf,0,0\n",
        "mni_x,mni_y,mni_z,head_x,head_y,head_z,unit\n1,2,3,1,2,3,m\n",
        "mni_x,mni_y,mni_z,head_x,head_y,head_z,mni_y\n1,2,3,1,2,3,4\n",
        "mni_x,mni_y,mni_z,head_x,head_y,head_z\n1,2,3,1,2,3,4\n",
    ],
)
def test_bad_csv(tmp_path, reader, data):
    table = tmp_path / "points.csv"
    table.write_text(data)
    with pytest.raises(ValueError):
        reader(table, tmp_path)


@pytest.mark.parametrize("reader,keyword", [(load, "coordinate_columns"), (project, "head_coordinate_columns")])
def test_custom_axes(tmp_path, reader, keyword, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError):
        reader("no.csv", tmp_path, base_dir=tmp_path)
    with pytest.raises(FileNotFoundError):
        reader("no.csv", tmp_path)
    table = tmp_path / "a.csv"
    table.write_text("a,b,c\n1,2,3\n")
    for last in ("a", "missing"):
        with pytest.raises(ValueError):
            reader(table, tmp_path, **{keyword: dict(x="a", y="b", z=last)})


def test_localization_identity_and_output_collisions(tmp_path):
    table = tmp_path / "p.csv"
    table.write_text("a,b,c,label,coordinate_stage,template_id\n1,2,3,Nz,mni_head,T\n4,5,6,Al2,mni_head,T\n")
    with pytest.raises(ValueError, match="CONFLICT"):
        load(table, tmp_path, template_id="Other")

    def read():
        return load("p.csv", tmp_path, base_dir=tmp_path, coordinate_columns=dict(x="b", y="c", z="a"))

    first, second = read(), read()
    assert first["output_handles"]["fiducials"] == 2
    assert first["output_handles"]["template_id"] == "T"
    assert first["output"]["rows"][0]["mni_z"] == 1
    assert not set(first["artifact_paths"]).intersection(second["artifact_paths"])
    with pytest.raises(FileExistsError):
        read()
    table.write_text("mni_x,mni_y,mni_z\n1,2,3\n")
    with pytest.raises(ValueError, match="STAGE"):
        load(table, tmp_path, coordinate_stage="invalid")
    assert loc._parse_float(None) is None


@pytest.mark.parametrize(
    "change",
    [
        dict(stage=None),
        dict(template_id=""),
        dict(ids=[1, 1]),
        dict(ids=[0]),
        dict(ids=[True]),
        dict(ids=[1.2]),
        dict(xyz=[1, 2]),
        dict(xyz=["inf", 2, 3]),
        dict(xyz="123"),
        dict(configured="mni_cortex"),
    ],
)
def test_json_identity(tmp_path, change):
    source = tmp_path / "test.json"
    data = dict(
        template_id=change.get("template_id", "T"),
        stage=change.get("stage", "mni_head"),
        channels=[dict(channel_id=i, head_mni_mm=change.get("xyz", [1, 2, 3])) for i in change.get("ids", [1])],
    )
    source.write_text(json.dumps(dict(registration=data)))
    with pytest.raises(ValueError):
        load(source, tmp_path, coordinate_stage=change.get("configured", "unknown"))


@pytest.mark.parametrize(
    "invalid", ["stage", "saved_stage", "nan", "complex", "shape", "w", "id", "complex_id", "map", "row"]
)
def test_mat_identity(tmp_path, invalid):
    from scipy.io import savemat

    mat = tmp_path / "p.mat"
    mapping = tmp_path / "indices.csv"
    mapping.write_text("row_index,channel_id\n" + {"row": "2,1", "map": "1,0"}.get(invalid, "1,1") + "\n")
    xyz = {"w": [1, 2, 3, 1.000001], "nan": [1, np.nan, 3, 1], "shape": [1, 2, 3], "complex": [1 + 2j, 2, 3, 1]}.get(
        invalid, [1, 2, 3, 1]
    )
    savemat(
        mat,
        {
            "preproc_info": dict(
                ch_MNI_mm=xyz,
                channel_id={"id": 1.2, "complex_id": 1 + 1j}.get(invalid, 1),
                coordinate_stage="mni_head" if invalid == "saved_stage" else "mni_cortex",
            )
        },
    )
    with pytest.raises(ValueError):
        load(
            mat,
            tmp_path,
            template_id="T",
            channel_mapping_path=mapping,
            coordinate_stage="mni_head" if invalid == "stage" else "unknown",
        )


def test_unrecognized_source(tmp_path):
    path = tmp_path / "data.tsv"
    path.touch()
    with pytest.raises(ValueError, match="FORMAT"):
        load(path, tmp_path)
    with pytest.raises(FileNotFoundError):
        proj.NirsspmSurfaceProjector.from_reference_dir(tmp_path)


def test_projection_reference_and_overwrite(tmp_path, monkeypatch):
    table = tmp_path / "test.csv"
    table.write_text(
        "head_x,head_y,head_z,projection_kind,projected_mni_x,projected_mni_y,projected_mni_z\n"
        "1,2,3,reference,1,2,8\n2,3,4,ch,,0,0\n,1,2,ch,3,4,5\n"
    )
    fake = SimpleNamespace(
        reference_dir=tmp_path, surface_reference_count=17, project_head_to_cortex=lambda points: points
    )
    monkeypatch.setattr(proj.NirsspmSurfaceProjector, "from_reference_dir", lambda ref: fake)

    def run():
        return project("test.csv", tmp_path, base_dir=tmp_path)

    result = run()
    assert result["output_handles"]["validation"]["mean_distance_mm"] == 5
    assert result["output_handles"]["rows"] == 2 and result["warnings"]
    assert run()["artifact_paths"] == result["artifact_paths"]
    table.write_text("head_x,head_y,head_z\n1,2,3\n")
    assert run()["output_handles"]["validation"] == {"matched_reference_rows": 0}
    with pytest.raises(FileExistsError):
        run()
    result["artifact_paths"][-1].write_text("{")
    with pytest.raises(FileExistsError):
        run()
    fake.project_head_to_cortex = lambda points: [[0, 1, np.inf]]
    with pytest.raises(ValueError):
        run()
    assert proj._parse_float(None) is None


def test_distance_scale():
    metrics = proj._summarize_distances([1e300, 1e300])
    for name in ("rmse", "median", "mean"):
        assert metrics[name + "_distance_mm"] == 1e300
