from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.io import savemat

from fnirs_flow.execution import acquisition_handlers as handlers
from fnirs_flow.execution import nirs_spm_group as group
from fnirs_flow.execution import optical_geometry as optical
from fnirs_flow.execution.operation_contracts import OperationContext
from tests.test_geometry_integrity import PAIR, geo
from tests.test_scientific_scale_contracts import _call
from tests.test_subject_map_contract import params


def context(**p):
    return OperationContext(None, None, p)


def test_assign_probe_produces_physical_optode_positions_and_aliases(tmp_path):
    with pytest.raises(ValueError, match="validity"):
        handlers.select_channels(context(selection_source="validity"))
    path = tmp_path / "probe.csv"
    path.write_text("label,x,y,z\nS1,0,0,0\nD1,3,4,0\n")
    points = geo.read_digitize(path, source_unit="cm", source_frame="device")
    p = dict(_inputs=dict(mapping=PAIR, points=points), distance_source="digitized", export_nfri_inputs=True)
    with pytest.raises(ValueError, match="OUTPUT_DIRECTORY"):
        handlers.assign_probe_geometry(context(**p))
    result = handlers.assign_probe_geometry(context(**p, _outdir=tmp_path))["geometry"]
    assert result["export_aliases"] == [dict(channel_id=42, export_label="CH01")]
    assert result["channels"][0]["distance_mm"] == 50.0
    assert "CH01,15.0,20.0" in (tmp_path / "others.csv").read_text()
    assert (tmp_path / "origin.csv").read_text().startswith("Label")


@pytest.mark.parametrize(
    "change,code",
    [
        (dict(stage="subject"), "MNI_MM"),
        (dict(reference_fit_rms_mm=[0.2, np.nan]), "TOLERANCE"),
        (dict(reference_fit_rms_mm=[-0.1]), "TOLERANCE"),
        (dict(reference_fit_rms_mm=[1.0, None]), "TOLERANCE"),
    ],
)
def test_registration_acceptance_requires_finite_rms(change, code, monkeypatch, tmp_path):
    from fnirs_flow.acquisition import registration

    metadata = {**dict(stage="mni_cortex", unit="mm", reference_fit_rms_mm=[0.1]), **change}
    monkeypatch.setattr(registration, "register_nfri", lambda geometry, reference: metadata)
    with pytest.raises(ValueError, match=code):
        handlers.nirs_spm_spatial_registration_projection(
            context(_outdir=tmp_path, _inputs={"geometry": {}}, max_registration_rms_mm=1.0)
        )
    assert not list(tmp_path.iterdir())


def test_group_mat_invalid_statistics_fail_before_export(tmp_path, monkeypatch):
    p = params(tmp_path)
    for name in ("spm_SpUtil.m", "Contents.m", "spm_sp.m", "spm_svd.m", *group._ORIGINAL):
        (tmp_path / name).write_bytes(b"% fixture")
    monkeypatch.setattr(group, "trusted_spm_root", lambda *a: tmp_path)
    monkeypatch.setattr(group, "_ORIGINAL", dict.fromkeys(group._ORIGINAL, sha256(b"% fixture").hexdigest()))
    monkeypatch.setattr(group, "_original_viewer_block", lambda code: "")

    def invalid(directory, *a, **kw):
        savemat(directory / "ginterp_T_1_leftHbO.mat", dict(index_mask=[12, 13], stat=[np.nan, 2.0], df=[1, 4]))
        savemat(directory / "derived.mat", dict(LKC=[1.0, 2.0, 3.0]))

    monkeypatch.setattr(group, "run_spm_script", invalid)
    with pytest.raises(ValueError, match="invalid statistics"):
        group.nirs_spm_group(p)


def test_alignment_and_encoder_boundary_checks(tmp_path, monkeypatch):
    pytest.importorskip("mtrenirs.models")
    import torch
    from mtrenirs.alignment import MtSi1005
    from mtrenirs.models import MtReNIRS

    opts = dict(channel_names=list("abcd"), channel_types=["hbo"] * 4, sfreq=10)
    xyz = [[-0.03, 0.08, 0.05], [-0.01, 0.085, 0.055], [0.03, 0.08, 0.05], [0.01, 0.085, 0.055]]
    x = np.random.default_rng(33).normal(size=(4, 100))
    call = _call("montage", x, positions_m=xyz, **opts)
    montage = optical.montage_alignment(call)
    with monkeypatch.context() as patch:
        patch.setattr(MtSi1005, "align", lambda **kw: SimpleNamespace(valid=np.array([False] * 4)))
        with pytest.raises(ValueError, match="Unmapped"):
            optical.montage_alignment(call)
    embed = _call("embed", x, montage=montage, **opts)
    monkeypatch.chdir(tmp_path)
    shadow = tmp_path / "mtrenirs-10s"
    shadow.touch()
    with pytest.raises(ValueError, match="shadows"):
        optical.embedding(embed)
    shadow.unlink()
    invalid = tmp_path / "bad.ckpt"
    invalid.write_bytes(b"bad")
    with monkeypatch.context() as patch:
        patch.setattr(MtReNIRS, "_resolve_checkpoint", lambda name: invalid)
        with pytest.raises(ValueError, match="pinned"):
            optical.embedding(embed)
    monkeypatch.setattr(MtReNIRS, "embed", lambda *a, **kw: torch.full((1, 1, 4, 8), float("nan")))
    with pytest.raises(ValueError, match="finite"):
        optical.embedding(embed)
