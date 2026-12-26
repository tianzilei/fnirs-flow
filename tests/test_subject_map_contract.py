"""Subject-level NIRS-SPM maps, including very small covariance units."""

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.execution import nirs_spm_group as group


def write(root, name, pixels=(12, 13), beta=None, cov=None):
    record = dict(
        subject_id=name, beta_path=name + "_interp_beta_leftHbO.mat", covariance_path=name + "_interp_cov_leftHbO.mat"
    )
    savemat(root / record["beta_path"], dict(index_mask=pixels, interp_beta=np.eye(2) if beta is None else beta))
    savemat(
        root / record["covariance_path"],
        dict(index_mask=pixels, interp_var=[1.0, 2.0], df=[1, 4], xCor=np.eye(2) if cov is None else cov),
    )
    return record


def read(root, record, contrast=(1.0, 0.0)):
    return group._load_map(root, record, np.array(contrast), 100, "left", "HbO")


@pytest.mark.parametrize(
    "cov",
    [
        np.diag([1.0, -1.0]),
        np.diag([1e-30, -1e-30]),
        np.array([[1.0, 1.0], [0.0, 1.0]]) * 1e-30,
        np.diag([0.0, 1.0]),
        np.eye(2) * np.nan,
        np.eye(2) * (1 + 1j),
    ],
)
def test_bad_covariance(tmp_path, cov):
    with pytest.raises(ValueError):
        read(tmp_path, write(tmp_path, "a", cov=cov))


def test_map_shape_and_scale(tmp_path):
    rec = write(tmp_path, "A", cov=np.eye(2) * 1e-240)
    assert read(tmp_path, rec)[1]["xCor"][0, 0] == 1e-240
    with pytest.raises(ValueError):
        read(tmp_path, write(tmp_path, "B"), (1e300, 1.0))
    for name in ("bad.csv", "wrong.mat"):
        with pytest.raises(ValueError):
            read(tmp_path, dict(rec, beta_path=name))
    savemat(tmp_path / rec["beta_path"], dict(index_mask=[1]))
    with pytest.raises(ValueError):
        read(tmp_path, rec)
    with pytest.raises(ValueError):
        group._original_viewer_block(b"empty")


def params(root):
    return dict(
        method="nirs_spm_v4r1",
        view="left",
        chromophore="HbO",
        contrast=[1, 0],
        _project_dir=root,
        subjects=[write(root, "A"), write(root, "B", beta=2 * np.eye(2))],
    )


@pytest.mark.parametrize(
    "change",
    [dict(method="unknown"), dict(statistic="z"), dict(contrast=[0, 0]), dict(subjects=[]), dict(subjects=[{}, {}])],
)
def test_group_preflight(tmp_path, change):
    with pytest.raises(ValueError):
        group.nirs_spm_group({**params(tmp_path), **change})


def test_group_map_independence_and_coverage(tmp_path, monkeypatch):
    # Exercise preflight only. No external numerical engine is started.
    monkeypatch.setattr(group, "trusted_spm_root", lambda path, base: tmp_path)
    p = params(tmp_path)
    with pytest.raises(ValueError, match="spm_path"):
        group.nirs_spm_group(p)
    for file in ["spm_SpUtil.m", "Contents.m", "spm_sp.m", "spm_svd.m", *group._ORIGINAL]:
        (tmp_path / file).write_bytes(b"")
    with pytest.raises(ValueError, match="original"):
        group.nirs_spm_group(p)
    monkeypatch.setattr(group, "_ORIGINAL", {})
    first, second = p["subjects"]
    for a, b, reason in [
        (first, dict(second, covariance_path=first["covariance_path"]), "separate covariance"),
        (first, write(tmp_path, "C", pixels=[13, 12], beta=[[0, 1], [1, 0]]), "identical subject"),
        (first, write(tmp_path, "D", pixels=[14, 15], beta=np.eye(2) * 2), "no pixels"),
        (
            write(tmp_path, "E", pixels=[362, 363]),
            write(tmp_path, "F", pixels=[362, 363], beta=np.eye(2) * 3),
            "interior",
        ),
    ]:
        with pytest.raises(ValueError, match=reason):
            group.nirs_spm_group(dict(p, subjects=[a, b]))
