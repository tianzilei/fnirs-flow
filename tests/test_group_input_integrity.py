"""Regression tests for participant identity, repeated recordings and feature alignment."""

import json
import shutil

import pytest

from fnirs_flow.application.data_use_cases import import_project_participant_table
from fnirs_flow.application.run_exports import copy_compiled_inputs
from fnirs_flow.data.group_analysis import build_group_design_matrix, fit_group_glm
from fnirs_flow.data.participant_tables import (
    ColumnRoleMap,
    load_participant_table_from_artifacts,
    participant_fingerprint,
    read_participant_table,
    write_participant_table_artifacts,
)
from fnirs_flow.execution.group_summary import generate_group_summary
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.infrastructure.project_store import ProjectStore


def _run(i, repeat=1):
    return RunExecutionResult(
        run_id=f"sub-{i:02}_run-{repeat}",
        status="completed",
        roi_results=[{"roi_name": "R", "task_beta_mean": i, "task_beta_beta_mean": 9}],
        channel_results=[{"channel": "S1_D1", "task_beta": i, "task_beta_beta": 9}],
    )


def _table(root, size=4):
    path = root / "participants.tsv"
    rows = [f"sub-{i:02}\t{'A' if i % 2 else 'B'}\t{100 - i}" for i in range(1, size + 1)]
    path.write_text("participant_id\tgroup\tbeta\n" + "\n".join(rows), encoding="utf-8")
    return path


@pytest.mark.parametrize("size", [25, 26, 30])
def test_snapshot_survives_reopen_and_wrong_working_directory(tmp_path, monkeypatch, size):
    path = _table(tmp_path, size)
    store = ProjectStore(tmp_path / "projects")
    pid = store.create("Metadata").id
    import_project_participant_table(store, pid, str(path))
    path.write_text("participant_id\tgroup\nsub-99\tB\n")
    monkeypatch.chdir(tmp_path)
    original = load_participant_table_from_artifacts(store.get_output_dir(pid) / "compiled")
    bundle = next((tmp_path / "projects").glob("*.fnirsflow"))
    moved = tmp_path / "moved"
    moved.mkdir()
    shutil.copy2(bundle, moved)
    reopened = ProjectStore(moved)
    reopened.get_flow(pid)
    restored = load_participant_table_from_artifacts(reopened.get_output_dir(pid) / "compiled")
    assert restored.column_role_map == original.column_role_map
    assert participant_fingerprint(restored) == participant_fingerprint(original)
    out = tmp_path / "attempt"
    copy_compiled_inputs(reopened.get_output_dir(pid) / "compiled", out)
    compiled = out / "compiled"
    assert len(json.loads((compiled / "participant_table_preview.json").read_text())) == 25
    assert len(load_participant_table_from_artifacts(compiled).rows) == size
    generate_group_summary([_run(i) for i in range(1, size + 1)], out)
    folder = out / "derivatives/group"
    assert not (folder / "participant_table.snapshot").exists()
    assert json.loads((folder / "group_summary.json").read_text())["n_subjects_included"] == size
    snapshot = compiled / "participant_table.snapshot"
    snapshot.write_bytes(b"{}")
    with pytest.raises(ValueError, match="checksum"):
        load_participant_table_from_artifacts(compiled)
    snapshot.unlink()
    with pytest.raises(ValueError, match="Re-import"):
        load_participant_table_from_artifacts(compiled)


def test_runs_preserve_subject_counts_measurements_and_contrast_names(tmp_path):
    write_participant_table_artifacts(read_participant_table(_table(tmp_path)), tmp_path / "compiled")
    folder = tmp_path / "derivatives/group"
    runs = [_run(i) for i in range(1, 5)] + [_run(1, 2)]
    generate_group_summary(runs, tmp_path)
    for kind in ("group_summary", "channel_group_summary"):
        summaries = json.loads((folder / f"{kind}.json").read_text())["summaries"]
        assert {row["contrast"]: row["mean_beta"] for row in summaries} == {"task": 2.5, "task_beta": 9}
    rows = json.loads((folder / "contrast_results.json").read_text())["rows"]
    row = next(item for item in rows if item["source_contrast"] == "task")
    assert (row["n_subjects"], row["degrees_of_freedom"]) == (4, 2)
    assert row["estimate"] == pytest.approx(1)
    failed = RunExecutionResult(run_id="sub-01_run-3", status="failed")
    for order in ([failed, *runs], [*runs, failed]):
        generate_group_summary(order, tmp_path)
        for kind in ("group_summary", "channel_group_summary"):
            result = json.loads((folder / f"{kind}.json").read_text())
            assert result["excluded_subjects"] == ["sub-01"]
            assert result["n_subjects_included"] == 3
        assert {row["n_subjects"] for row in json.loads((folder / "contrast_results.json").read_text())["rows"]} == {3}
    assert generate_group_summary([failed], tmp_path) is None
    assert not list(folder.glob("*group_summary.*"))
    assert not (folder / "contrast_results.json").exists()


def test_one_sample_analysis_without_groups(tmp_path):
    path = tmp_path / "ids.tsv"
    path.write_text("participant_id\nsub-01\nsub-02\nsub-03\n")
    write_participant_table_artifacts(read_participant_table(path), tmp_path / "compiled")
    generate_group_summary([_run(i) for i in range(1, 4)], tmp_path, {"design_type": "one_sample_t"})
    assert (tmp_path / "derivatives/group/contrast_results.json").is_file()


def test_pairing_is_feature_specific_and_rejects_duplicates():
    rows = [
        dict(participant_id=f"sub-{i}", roi=r, condition=c, beta=v)
        for i in (1, 2, 3)
        for r, scale in [("R1", 1), ("R2", 10)]
        for c, v in [("pre", 0), ("post", i * scale)]
    ]
    for order in (rows, sorted(rows, key=lambda row: row["roi"], reverse=True)):
        design = build_group_design_matrix(order, design_type="paired_t")
        results = fit_group_glm(design).contrasts
        assert {item["roi"]: item["estimate"] for item in results} == pytest.approx({"R1": 2, "R2": 20})
    with pytest.raises(ValueError, match="PAIRING_DUPLICATE"):
        build_group_design_matrix([*rows, rows[0]], design_type="paired_t")


@pytest.mark.parametrize("design", ["two_sample_t", "full_factorial", "flexible_factorial"])
@pytest.mark.parametrize("value", [None, "", " ", float("nan")])
def test_missing_levels_are_never_reference_rows(design, value):
    rows = [dict(participant_id=f"sub-{i}", group=g, beta=i) for i, g in enumerate(["A", "B", value])]
    with pytest.raises(ValueError, match="GROUP_METADATA_MISSING"):
        build_group_design_matrix(rows, design_type=design)


def test_identifier_column_preserves_leading_zeroes(tmp_path):
    path = tmp_path / "ids.csv"
    path.write_text("code,age\n001,21\n1,33\n")
    table = read_participant_table(path, column_role_map=ColumnRoleMap(id_column="code"))
    assert table.rows == [{"code": "001", "age": 21}, {"code": "1", "age": 33}]


@pytest.mark.parametrize("size", [2, 4])
def test_group_model_reports_unestimable_features(tmp_path, size):
    from fnirs_flow.execution.group_executor import finalize_group_model_atoms
    from fnirs_flow.execution.group_model import write_group_model_outputs
    from fnirs_flow.execution.models import AtomExecutionResult

    rows = [dict(participant_id=f"p{i}", group="AB"[i % 2], channel="S1", source_contrast="task", beta=i + 0.1)
            for i in range(size)]
    folder = tmp_path / "derivatives/group"
    folder.mkdir(parents=True)
    write_group_model_outputs(rows + [dict(row, channel="S2") for row in rows[:2]], "group", folder)
    summary = json.loads((folder / "group_feature_summary.json").read_text())
    assert summary["total_features"] == 2
    assert summary["estimated_features"] == int(size == 4)
    assert summary["excluded_features"][-1] == {
        "channel": "S2", "source_contrast": "task", "n_observations": 2, "design_rank": 2,
        "n_design_columns": 2, "degrees_of_freedom": 0, "reason": "insufficient_residual_df",
    }
    for op in ("group_level_glm", "group_contrast"):
        item = AtomExecutionResult(
            atom_id=op, status="completed", output_handles={"status": "deferred_to_group_summary"},
            provenance={"operation": op},
        )
        finalize_group_model_atoms([item], tmp_path)
        assert item.status == ("completed" if size == 4 else "failed")
        assert item.output_handles["estimated_features"] == int(size == 4)
    if size == 4:
        kept = json.loads((folder / "contrast_results.json").read_text())["rows"]
        assert {r["channel"] for r in kept} == {"S1"}
    write_group_model_outputs([], "group", folder)
    assert not (folder / "group_feature_summary.json").exists()


def test_retained_revision_restores_complete_participant_table(tmp_path):
    root = tmp_path / "projects"
    store = ProjectStore(root)
    pid = store.create("Metadata").id
    import_project_participant_table(store, pid, str(_table(tmp_path, 30)))
    revision = store.read_current_revision(pid)
    original = load_participant_table_from_artifacts(store.get_output_dir(pid) / "compiled")
    import_project_participant_table(store, pid, str(_table(tmp_path, 4)))
    store.restore_bundle_revision(pid, revision, base_revision=store.read_current_revision(pid))
    reopened = ProjectStore(root)
    reopened.get_flow(pid)
    restored = load_participant_table_from_artifacts(reopened.get_output_dir(pid) / "compiled")
    assert restored.rows == original.rows
    assert participant_fingerprint(restored) == participant_fingerprint(original)


def test_channel_roi_and_model_agree_after_repeated_runs(tmp_path):
    import csv

    table = tmp_path / "participants.tsv"
    table.write_text("participant_id\nsub-01\n")
    write_participant_table_artifacts(read_participant_table(table), tmp_path / "compiled")
    runs = []
    for idx, beta in enumerate([1e16, 1., -1e16]):
        run = _run(1, idx + 1)
        run.roi_results = [{"roi": "motor", "task_beta_mean": beta}]
        run.channel_results = [{"channel": "CH1", "task_beta": beta}]
        runs.append(run)
    for order in [runs, runs[::-1]]:
        generate_group_summary(order, tmp_path)
        directory = tmp_path / "derivatives/group"
        for name in ["channel_group_summary", "group_summary"]:
            result = json.loads((directory / (name + ".json")).read_text())["summaries"]
            assert len(result) == 1 and result[0]["n_subjects"] == 1
            assert result[0]["mean_beta"] == 1 / 3
        with (directory / "analysis_table.csv").open() as f:
            row, = csv.DictReader(f)
        assert float(row["beta"]) == 1 / 3


@pytest.mark.parametrize("scale", [1e-200, 1e200])
def test_channel_sample_sd_preserves_measurement_units(tmp_path, scale):
    runs = [_run(i + 1) for i in range(3)]
    for i, run in enumerate(runs):
        run.roi_results = []
        run.channel_results = [dict(channel="CH1", task_beta=scale * (i - 1))]
    generate_group_summary(runs, tmp_path)
    path = tmp_path / "derivatives/group/channel_group_summary.json"
    row, = json.loads(path.read_text())["summaries"]
    assert row["std_beta"] == scale
    assert row["mean_beta"] == 0.


@pytest.mark.parametrize("values", [[float("nan")], ["1e-999"], [-1.7e308, 1.7e308]])
def test_invalid_channel_summary_never_emits_bad_results(tmp_path, values):
    runs = [_run(i + 1) for i in range(len(values))]
    for run, value in zip(runs, values, strict=True):
        run.roi_results = []
        run.channel_results = [dict(channel="CH1", task_beta=value)]
    with pytest.raises(ValueError):
        generate_group_summary(runs, tmp_path)
    assert not list((tmp_path / "derivatives/group").glob("channel_group_summary.*"))
