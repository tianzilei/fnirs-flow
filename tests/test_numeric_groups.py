"""Verify group metadata requirements and channel sample selection under rescaling."""

from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.data.participant_tables import read_participant_table
from fnirs_flow.execution import group_executor as g
from fnirs_flow.execution import recording_clusters as c


def run_atom(p, operation, table=None, **params):
    dag = {
        "execution_layers": [["A"]],
        "atoms": [dict(atom_id="A", execution_scope="group", operation=operation, parameters=params)],
    }
    return g.GroupExecutor(NS())._execute_group_scope_atoms(dag, p, g.GroupInputs(p / "compiled", table))[0]


@pytest.mark.parametrize(
    "op",
    [
        "participant_table_input",
        "participant_metadata_validate",
        "participant_label_projection",
        "participant_site_projection",
        "participant_covariate_projection",
        "participant_dpf_projection",
        "participant_outcome_projection",
        "combat_preflight",
        "observation_pairing_projection",
        "localization_projection_import",
        "nirs_spm_surface_projection",
        "fnirs_filename_inventory",
    ],
)
def test_missing_coverage(tmp_path, op):
    r = run_atom(tmp_path, op)
    assert r.status == "failed" and r.error_code == "GROUP_EXECUTION_VALIDATION_ERROR"
    assert "MISSING" in r.error or "path" in r.error


def test_reviewed_snapshot(tmp_path, monkeypatch):
    f = tmp_path / "participants.csv"
    f.write_text("participant_id,age,include,group\nsub-01,31,1,A\nsub-02,40,1,B\n")
    table = read_participant_table(f)
    monkeypatch.setattr(g, "participant_requirement", lambda p: "f" * 64)
    r = run_atom(tmp_path, "participant_table_input", table, path="old/file")
    assert "differs" in r.error
    monkeypatch.setattr(g, "participant_requirement", lambda p: g.participant_fingerprint(table))
    r = run_atom(tmp_path, "participant_table_input", table, path="old/file")
    assert r.status == "completed" and r.output_handles["rows"] == 2
    r = run_atom(tmp_path, "group_contrast")
    assert r.output_handles["status"] == "deferred_to_group_summary"


def raw(rate=10, n=256):
    t = np.arange(n)
    data = np.vstack([1e200 * np.sin(t), 1e-200 * np.sin(t), np.cos(t), np.cos(t), np.ones(n)])

    def get_data(start, stop):
        return data[:, start:stop]

    info = {"sfreq": rate, "chs": [{"loc": np.r_[np.zeros(9), w]} for w in [760, 760, 0, 0, np.nan]]}
    return NS(
        ch_names=list("ABCDE"),
        get_data=get_data,
        get_channel_types=lambda: ["fnirs_cw_amplitude"] * 2 + ["hbo", "hbo", "fnirs_od"],
        n_times=n,
        info=info,
    )


@pytest.mark.parametrize(
    "rate,n,start,end,k,reason",
    [(0, 32, 0, None, None, "sampling"), (10, 32, 4, None, None, "range"), (10, 32, 0, 1, 2, "at least 20")],
)
def test_invalid_time_axis(tmp_path, monkeypatch, rate, n, start, end, k, reason):
    monkeypatch.setattr(c, "read_raw_snirf", lambda *a, **kw: raw(rate, n))
    with pytest.raises(ValueError, match=reason):
        c.cluster_recording_channels(tmp_path, "test", start, end, k)


@pytest.mark.parametrize("k", [2, None])
def test_channel_scale_separation(tmp_path, monkeypatch, k):
    src = raw()
    monkeypatch.setattr(c, "read_raw_snirf", lambda *a, **kw: src)
    report = c.cluster_recording_channels(tmp_path, "test", 0.1, 5.1, k)
    assert report.sampled_times == 50 and report.insufficient == [4]
    assert [(r.signal, r.channels) for r in report.clusters] == [("Intensity 760 nm", [0, 1]), ("HbO", [2, 3])]
    assert c._signal_label(src, 3, "stim") == "stim" and c._signal_label(src, 3, "hbr") == "HbR"
    sparse = np.array([0, 2, 1000001, 1000002])
    src.get_data = lambda start, stop: np.tile(np.arange(start, stop), (5, 1))
    np.testing.assert_array_equal(c._aligned_samples(src, sparse), np.tile(sparse, (5, 1)))
    with pytest.raises(ValueError, match="No channels"):
        c._allocate_clusters({}, 1)
