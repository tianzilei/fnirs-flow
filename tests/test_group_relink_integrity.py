import json

import numpy as np
import pytest

from fnirs_flow.data import group_analysis as glm
from fnirs_flow.data import participant_tables as pt
from fnirs_flow.execution.group_inputs import relink_participants
from fnirs_flow.execution.group_model import _write_contrast_effects_svg, write_group_model_outputs
from tests.test_group_model_contracts import _rows


@pytest.mark.parametrize("kind", ["T", "F"])
def test_covariance_at_float_boundary_cannot_publish_infinite_statistics(kind, monkeypatch):
    design = glm.build_group_design_matrix(_rows(), design_type="one_sample_t")
    spec = glm.GroupContrastSpec("mean", kind, weights=[1.0], weight_matrix=[[1.0]])
    # Isolate the inference boundary from the covariance estimator. A positive,
    # invertible standard error can still imply an unrepresentable statistic.
    monkeypatch.setattr(glm, "_covariance_factor", lambda *a, **k: np.array([[5.0e-309 if kind == "T" else 1.0e-160]]))
    with pytest.raises(ValueError, match="numeric range"):
        glm.fit_group_glm(design, contrasts=[spec])


def test_large_finite_f_and_t_never_square_for_disabled_permutations(monkeypatch):
    design = glm.build_group_design_matrix(_rows(), design_type="one_sample_t")
    monkeypatch.setattr(glm, "_covariance_factor", lambda *a, **k: np.array([[1.0e-160]]))
    result = glm.fit_group_glm(design)
    assert np.isfinite(result.contrasts[0]["t_value"])
    assert result.contrasts[0]["permutation_p_value"] == ""


@pytest.mark.parametrize(
    "mode", ["no_uri", "missing", "roles", "name", "size", "legacy", "same_size_different", "recorded"]
)
def test_participant_identity_on_legacy_and_reviewed_relink(tmp_path, mode):
    data = tmp_path / "sub.tsv"
    data.write_text("participant_id\tgroup\tinclude\tage\nsub-A\tcase\tinclude\t2e1\n")
    comp = tmp_path / "compiled"
    group = comp / "derivatives/group"
    group.mkdir(parents=True)
    table = pt.read_participant_table(data)
    assert table.rows[0]["age"] == 20
    assert pt._is_included(table.rows[0], "include")
    if mode != "roles":
        (group / "column_role_map.json").write_text(table.column_role_map.model_dump_json())
    source = dict(path="other.tsv" if mode == "name" else "sub.tsv", size_bytes=data.stat().st_size + (mode == "size"))
    if mode in {"same_size_different", "recorded"}:
        source["participant_input_sha256"] = pt.participant_fingerprint(table)
    (group / "participant_table_manifest.json").write_text(json.dumps(source))
    uri = "external-data://study/sub.tsv"
    if mode == "missing":
        data.unlink()
    if mode == "same_size_different":
        data.write_text(data.read_text().replace("case", "ctrl"))
    manifest = dict(metadata_tables=[dict(table_kind="participant", uri="" if mode == "no_uri" else uri)])
    if mode in {"legacy", "recorded"}:
        relink_participants(comp, manifest, tmp_path)
        assert pt.load_participant_table_from_artifacts(comp).rows == table.rows
    else:
        with pytest.raises(ValueError, match="Re-import|differ"):
            relink_participants(comp, manifest, tmp_path)
        assert not (comp / "participant_table.snapshot").exists()


def test_participant_numeric_flags_and_exact_integer_exponents():
    assert pt._coerce_cell("9007199254740993e0") == 9007199254740993
    assert pt._is_included(dict(i="included"), "i")
    assert not pt._is_included(dict(i="exclude"), "i")
    with pytest.raises(ValueError, match="range"):
        pt._coerce_cell("1e-900")


def test_summary_excludes_unestimable_contrasts_and_nonfinite_figures(tmp_path):
    path = tmp_path / "effects.svg"
    for values in ([], ["unknown"], [np.inf, np.nan]):
        _write_contrast_effects_svg(path, [dict(estimate=x) for x in values])
        assert not path.exists()
    write_group_model_outputs([dict(participant_id="a", beta=3.0)], "group", tmp_path)
    assert (tmp_path / "analysis_table.csv").is_file()
    assert not (tmp_path / "group_design_spec.json").is_file()
    write_group_model_outputs(_rows(), "group", tmp_path, group_config={"contrasts": []})
    blocked = json.loads((tmp_path / "group_glm_validation.json").read_text())
    assert blocked["status"] == "blocked" and "empty" in blocked["error"]
    assert not (tmp_path / "contrast_results.csv").exists()


@pytest.mark.parametrize("observe", [False, True])
def test_group_observation_and_deferred_summary_receipt(tmp_path, observe):
    from types import SimpleNamespace

    from fnirs_flow.execution.group_executor import GroupExecutor, finalize_group_model_atoms

    op = "mean_response"
    registry = SimpleNamespace(
        get=lambda name: SimpleNamespace(execution_route="generic_scientific"),
        execute=lambda name, ctx: {"mean": float(np.mean(ctx.raw))},
    )
    events = []
    host = SimpleNamespace(registry=registry, atom_observer=(lambda *a: events.append(a)) if observe else None)
    nodes = [
        dict(atom_id=name, operation=name, execution_scope="group", parameters={"data": [1.0, 3.0]})
        for name in (op, "group_summary")
    ]
    results = GroupExecutor(host)._execute_group_scope_atoms(
        dict(atoms=nodes, execution_layers=[[op], ["group_summary"]]), tmp_path
    )
    assert all(r.status == "completed" for r in results), results
    assert results[0].artifacts
    if not observe:
        assert not events
        finalize_group_model_atoms(results, tmp_path)
        assert results[1].status == "failed" and results[1].output_handles == {"status": "blocked"}
        return
    assert events[0][0] == op and events[0][-1] == {"mean": 2.0}
    (tmp_path / "derivatives/group/group_summary.csv").write_text("mean_beta\n2\n")
    finalize_group_model_atoms(results, tmp_path)
    assert results[1].output_handles == dict(status="completed", tables=["group_summary.csv"])


def test_invalid_participant_input_cannot_publish_group_summary(tmp_path):
    from fnirs_flow.execution.group_summary import generate_group_summary

    path = tmp_path / "bad.csv"
    path.write_text("participant_id,group\ns1,A\ns1,B\n")
    table = pt.read_participant_table(path)
    with pytest.raises(ValueError, match="Invalid participant table"):
        generate_group_summary([], tmp_path, participant_input=table, use_output_inputs=False)
    assert not (tmp_path / "derivatives/group/group_summary.csv").exists()


def test_repeated_measurements_preserve_low_terms():
    from fnirs_flow.execution.result_outputs import ROIResult, compute_group_statistics

    results = [ROIResult(roi="R", subject="a", beta=x, t_stat=x) for x in (1e16, 1.0, -1e16)]
    results.append(ROIResult(roi="R", subject="b", beta=1.0, t_stat=1.0))
    (summary,) = compute_group_statistics(results)
    assert summary.mean_beta == pytest.approx(2 / 3)
    assert summary.mean_t_stat == pytest.approx(2 / 3)


@pytest.mark.parametrize("power", [600, -600])
def test_group_mean_and_t_test_are_scale_invariant(power):
    from fnirs_flow.execution.result_outputs import ROIResult, compute_group_statistics

    def fit(scale):
        return compute_group_statistics(
            [ROIResult(roi="R", subject=str(i), beta=x * scale) for i, x in enumerate([1.0, 2.0, 4.0])]
        )[0]

    base = fit(1.0)
    scale = 2.0**power
    result = fit(scale)
    assert result.p_value == pytest.approx(base.p_value)
    assert result.std_beta / scale == pytest.approx(base.std_beta)
    np.testing.assert_allclose(np.array(result.confidence_interval) / scale, base.confidence_interval)


def test_summary_refuses_unrepresentable_uncertainty():
    from fnirs_flow.execution.result_outputs import ROIResult, compute_group_statistics

    with pytest.raises(ValueError, match="range"):
        compute_group_statistics([ROIResult(roi="R", subject=str(i), beta=x) for i, x in enumerate([1e308, -1e308])])
