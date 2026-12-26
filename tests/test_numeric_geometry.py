"""Rigid registration and joint-surface warp with known answers, invalid montage guards."""

from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.execution import optical_geometry as g

points = np.array([[10.0, 0.0, 0.0], [0.0, 12.0, 0.0], [0.0, 0.0, 8.0], [-10.0, 0.0, 0.0]])


def test_rigid_transform():
    rot = np.array([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    target = points @ rot + np.array([0.5, 2.0, 4.0])
    info = dict(measured_fiducials_mm=points, atlas_fiducials_mm=target, scalp_mm=points)
    result = g.scalp_registration(NS(observations=info))
    np.testing.assert_allclose(result["scalp_mm"], target, atol=1e-13, rtol=0)
    np.testing.assert_allclose(result["row_rotation"], rot, atol=1e-13, rtol=0)
    assert np.linalg.det(result["row_rotation"]) == pytest.approx(1)
    info["atlas_fiducials_mm"] = target[:3]
    with pytest.raises(ValueError, match="correspond"):
        g.scalp_registration(NS(observations=info))
    with pytest.raises(ValueError, match="non-collinear"):
        g._points([[1, 1, 1], [2, 2, 2], [3, 3, 3]])


@pytest.mark.parametrize("case", ["valid", "modes", "labels", "convergence"])
def test_warp(case, monkeypatch):
    mean = np.vstack([points, 0.5 * points])
    mode = np.zeros_like(mean)
    mode[:, 1] = 1.0
    params = dict(mean_vertices_mm=mean, modes_mm=[mode], tissues=["scalp"] * 4 + ["cortex"] * 4, min_separation_mm=0.0)
    call = NS(observations=dict(scalp_mm=points + [0.0, 1.0, 0.0]), parameters=params)
    if case == "valid":
        r = g.pca_warp(call)
        np.testing.assert_allclose(r["vertices_mm"], mean + mode, atol=1e-7, rtol=0)
        assert r["surface_order"] == ["scalp", "cortex"] and r["requires_mesh_qc"]
        return
    if case == "modes":
        params["modes_mm"] = [mode, 2 * mode]
    elif case == "labels":
        params["tissues"] = ["scalp"] * 8
    else:
        monkeypatch.setattr(g, "minimize", lambda *a, **kw: NS(success=False))
    with pytest.raises(ValueError, match=dict(modes="independent", labels="joint", convergence="converge")[case]):
        g.pca_warp(call)


def test_montage_preconditions():
    with pytest.raises(ValueError, match="bad channels"):
        g._montage(NS(observations=NS(get_channel_types=lambda: [], info=dict(bads=["S"])), parameters={}))
    names = ["A", "B", "C", "D"]
    types = ["hbo", "hbr"] * 2
    p = dict(channel_names=names, channel_types=types, positions_m=points, sfreq=10)
    call = NS(parameters=p, inputs={}, observations=np.tile(np.arange(100.0), (4, 1)))
    with pytest.raises(ValueError, match="metres"):
        g.montage_alignment(call)
    p["positions_m"] = points / 1000.0
    p["channel_names"] = ["A"] * 4
    with pytest.raises(ValueError, match="unique"):
        g.montage_alignment(call)
    p["channel_names"] = names
    with pytest.raises(ValueError, match="identical"):
        g.embedding(call)
    p["montage"] = dict(channel_names=names, channel_types=types, positions_1005_m=points[:3] / 1000.0)
    with pytest.raises(ValueError, match="geometry"):
        g.embedding(call)
    p["montage"]["input_geometry_sha256"] = g._geometry_digest(names, types, points / 1000.0)
    with pytest.raises(ValueError, match="shape"):
        g.embedding(call)
    p["montage"]["positions_1005_m"] = points / 1000.0
    call.observations[0] = 1.0
    with pytest.raises(ValueError, match="varying"):
        g.embedding(call)
