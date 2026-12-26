"""Guard numeric ranges, identical aliases and the final acceptance reconstruction."""

from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from fnirs_flow.adapters import hb_stimulus as hb
from fnirs_flow.adapters import vendor_processed_hb as v
from fnirs_flow.adapters.export_parameters import export_parameters
from fnirs_flow.data.frozen_manifest import _resolve
from fnirs_flow.execution import batch_adapter
from fnirs_flow.execution import batch_harmonization as bh
from fnirs_flow.execution import processed_hb_acceptance as a
from fnirs_flow.processed_hb import artifacts, io, vas


@pytest.mark.parametrize(
    "time,label", [([-1e308, 0.0, 1e308], "timestamp range"), ([0.0, 1e-320, 2e-320], "sampling rate")]
)
@pytest.mark.parametrize("read", [io.read_vendor_processed_hb, v.parse_vendor_processed_hb])
def test_clock_overflow(tmp_path, time, label, read):
    f = tmp_path / "raw.txt"
    from tests import test_processed_hb_reader_edges as h

    f.write_text(h.LABELS + h.COLUMNS + "".join(f"{t}\tA\t0\t1\t1\t1\t2\n" for t in time))
    with pytest.raises((v.ProcessedHbParseError, io.ProcessedHbParseError), match=label):
        read(f)


def test_repeated_triple_and_overflow(tmp_path):
    f = tmp_path / "raw.txt"
    f.write_text(
        "\t" * 4
        + "\t".join(["ch-1"] * 3 + ["CH-1"] * 3)
        + "\nTime(sec)\tTask\tMark\tCount"
        + "\toxyHb\tdeoxyHb\ttotalHb" * 2
        + "\n"
        + "".join(f"{i}\tA\t0\t0\t1\t2\t3\t2\t3\t5\n" for i in range(3))
    )
    with pytest.raises(io.ProcessedHbParseError, match="unique"):
        io.read_vendor_processed_hb(f)
    from tests import test_processed_hb_reader_edges as h

    f.write_text(h.LABELS + h.COLUMNS + "".join(f"{t}\tA\t0\t1\t1e308\t1e308\t-1e308\n" for t in range(3)))
    with pytest.raises(io.ProcessedHbParseError, match="HbT error"):
        io.read_vendor_processed_hb(f)
    f.write_text("\nignored\n" + h.COLUMNS + h.BODY)
    with pytest.raises(v.ProcessedHbParseError, match="unmapped"):
        v.parse_vendor_processed_hb(f)


def test_zero_padding():
    x = np.zeros((7, 1))
    x[3] = np.nan
    m = artifacts.detect_processed_hb_artifacts(
        NS(time_s=np.arange(7.0), hbo=x, hbr=x.copy(), channel_names=["x"], provenance={}),
        padding_seconds_each_side=0.0,
    )
    assert m.mask[3, 0] and not m.mask[0, 0] and m.policy_version == "2"


def test_hb_overflow():
    m = np.finfo(float).max
    y = np.array([[m, -m, -m], [0.0, -1.0, 1.0]])
    layout = (np.zeros((2, 3)), np.array([True, False]))
    with pytest.raises(ValueError, match="exceed numeric range"):
        hb._regress_nearest([y], ["a", "b"], layout, 1)


def test_accept_failed_rows_and_same_factors():
    from tests.test_contrast_reconstruction import tables

    beta, cov, contrast, design = tables()
    beta.append(dict(beta[0], calculation_status="failed"))
    cov.append(dict(cov[0], calculation_status="failed"))
    design.append({})
    assert a._reconstruct_contrasts(beta, cov, contrast, design) == dict(checked=1, failures=[], passed=True)
    _, p = export_parameters(dict(atom_type="beer_lambert_law", config=dict(ppf=[1.0, 2.0], DPF=[1, 2])))
    assert p["ppf"] == p["DPF"]


def test_input_resolution(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "rel").touch()
    assert _resolve("rel", None).resolve() == tmp_path / "rel"
    with pytest.raises(FileNotFoundError):
        _resolve("miss", None)
    with pytest.raises(FileNotFoundError):
        _resolve("rel", tmp_path / "other")
    adapter = Mock()
    adapter.artifacts.all.return_value = adapter.provenance.all.return_value = []
    monkeypatch.setattr(batch_adapter, "MneNirsAdapter", lambda **kw: adapter)
    run = batch_adapter.RunContext(run_id="one", data_path=str(tmp_path / "rel"))
    result = batch_adapter.run_batch_with_adapter(
        batch_adapter.DryRunResult(total_runs=1, planned_runs=[run]), {}, tmp_path / "out"
    )
    assert result.successful == [run]
    adapter.read_run.assert_called_once_with(str(tmp_path / "rel"))


def test_gram_matrix_rejection():
    from tests.test_harmonization_scales import cohort

    case = cohort()
    for i, r in enumerate(case["metadata"]):
        r["age"] = float(i % 2)
        r["age2"] = r["age"] + 1e-7 * (i == 5)
    case.update(continuous_covariates=["age", "age2"], categorical_covariates=[])
    with pytest.raises(ValueError, match="numerically confounded"):
        bh.harmonize_cohort(**case)


@pytest.mark.parametrize("invalid", ["fold_hash", "predictions"])
def test_vas_evaluation(invalid, monkeypatch):
    from tests.test_vas_paired_inference import inputs

    args = inputs()
    original = vas.nested_grouped_regression
    cnt = 0

    def injected(*a, **kw):
        nonlocal cnt
        r = original(*a, **kw)
        if cnt == 0:
            if invalid == "fold_hash":
                r["fold_hash"] = "mismatched"
            else:
                r["predictions"] = np.full_like(r["predictions"], np.nan)
        cnt += 1
        return r

    monkeypatch.setattr(vas, "nested_grouped_regression", injected)
    with pytest.raises(
        ValueError, match="FOLD_MISMATCH" if invalid == "fold_hash" else "Non-finite evaluated prediction"
    ):
        vas.run_continuous_vas_models(**args)


def test_nonfinite_rod_fit(monkeypatch):
    # A failed inner product must be rejected before computing the search radius.
    from fnirs_flow.adapters import nirsspm_projection as proj

    monkeypatch.setattr(np, "einsum", lambda *a, **kw: np.array([np.nan]))
    with pytest.raises(ValueError, match="Invalid surface projection distances"):
        proj.projection_bs([[1.0, 2.0, 3.0]], [0.0, 0.0, 0.0])


def test_unrepresentable_distance(tmp_path, monkeypatch):
    from fnirs_flow.adapters import nirsspm_projection as proj

    table = tmp_path / "xyz.csv"
    table.write_text(
        "head_x,head_y,head_z,projection_kind,projected_mni_x,projected_mni_y,projected_mni_z\n"
        "1,2,3,reference,-1e308,0,0\n"
    )
    projector = NS(
        reference_dir=tmp_path, surface_reference_count=17, project_head_to_cortex=lambda points: [[1e308, 0.0, 0.0]]
    )
    monkeypatch.setattr(proj.NirsspmSurfaceProjector, "from_reference_dir", lambda ref: projector)
    with pytest.raises(ValueError, match="discrepancy exceeds"):
        proj.run_nirsspm_surface_projection_csv(table, tmp_path)
