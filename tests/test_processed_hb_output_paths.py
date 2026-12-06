"""Path-safety regressions for processed-Hb derivative writers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fnirs_flow.execution.processed_hb_outputs import write_design_matrix, write_native_timestamps


def test_native_timestamps_rejects_traversal_record_id(tmp_path):
    outdir = tmp_path / "derivatives"

    with pytest.raises(ValueError):
        write_native_timestamps(outdir, "../../escaped", [0.0, 1.0])

    assert not (tmp_path / "escaped.csv.gz").exists()


def test_design_matrix_rejects_traversal_record_and_model_ids(tmp_path):
    outdir = tmp_path / "derivatives"
    bundle = SimpleNamespace(model_id="glm_v1", regressor_names=["a"], matrix=[[1.0]])

    with pytest.raises(ValueError):
        write_design_matrix(outdir, "../escaped", bundle)

    bundle.model_id = "../escaped"
    with pytest.raises(ValueError):
        write_design_matrix(outdir, "rec-1", bundle)


def test_native_timestamps_uses_record_id_verbatim_when_safe(tmp_path):
    outdir = tmp_path / "derivatives"

    relative, digest = write_native_timestamps(outdir, "sub-01_ses-01", [0.0, 0.5])

    assert relative == "native_timestamps/sub-01_ses-01.csv.gz"
    assert len(digest) == 64
    assert (outdir / relative).exists()
