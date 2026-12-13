"""Execution and package replay must use the reviewed cohort."""
import json
import zipfile

import pytest

from fnirs_flow.application.execution_use_cases import execute_compiled_project
from fnirs_flow.data.participant_tables import read_participant_table, write_participant_table_artifacts
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.service import ExecutionRequest
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import import_package, rerun_package
from fnirs_flow.exporters.package_verifier import verify_package
from tests.package_inputs import write_package_inputs


def test_execution_binds_cohort_and_requires_matching_reimport(tmp_path, monkeypatch):
    src = tmp_path / "source"
    compiled = src / "compiled"
    write_package_inputs(compiled)
    local = tmp_path / "data"
    local.mkdir()
    records = []
    for i in range(1, 8):
        path = local / f"sub-{i:02}_nirs.snirf"
        path.touch()
        records.append(dict(subject=f"{i:02}", relative_path=path.name, path=str(path)))
    manifest = dict(local_root=str(local), dataset_id="demo", subject_session_runs=records)
    (compiled / "data_manifest.json").write_text(json.dumps(manifest))
    atoms = [
        dict(atom_id="roi", operation="roi_output", execution_scope="run"),
        dict(atom_id="group", operation="group_summary", execution_scope="group"),
    ]
    (compiled / "execution_dag.json").write_text(json.dumps(dict(atoms=atoms, execution_layers=[["roi"], ["group"]])))

    def import_table(directory, excluded):
        table = tmp_path / f"cohort-{excluded}.tsv"
        table.write_text("participant_id\tgroup\tinclude\temail\n" + "".join(
            f"sub-{i:02}\t{'A' if i < 4 else 'B'}\t{int(i != excluded)}\tperson{i}@example.invalid\n"
            for i in range(1, 8)
        ))
        write_participant_table_artifacts(read_participant_table(table), directory)

    def controlled(runs, *args, **kwargs):
        return [RunExecutionResult(
            run_id=r.run_id, status="completed",
            roi_results=[dict(roi_name="R", task_beta_mean=float(r.subject) if r.subject != "07" else 100.0)],
        ) for r in runs]

    def check_summary(directory):
        group = directory / "derivatives/group"
        summary = json.loads((group / "group_summary.json").read_text())
        assert summary["n_subjects_included"] == 6
        assert summary["summaries"][0]["mean_beta"] == pytest.approx(3.5)
        assert (group / "contrast_results.json").is_file()

    import_table(compiled, 7)
    monkeypatch.setattr("fnirs_flow.execution.orchestrator.execute_runs", controlled)
    other = tmp_path / "other"
    import_table(other / "compiled", 1)
    for destination in (src, tmp_path / "new", other):
        result = execute_compiled_project(ExecutionRequest(project_dir=str(src), outdir=str(destination)))
        assert not result.failure_ids
        check_summary(destination)

    package = export_package(src, tmp_path / "demo.fnirsflow.zip")
    assert verify_package(package).valid
    with zipfile.ZipFile(package) as archive:
        for name in archive.namelist():
            assert not name.endswith(("participant_table_preview.json", "participant_table.snapshot"))
            assert b"@example.invalid" not in archive.read(name)

    imported = tmp_path / "imported"
    out = tmp_path / "rerun"
    import_package(package, imported, relink_data=True, data_root=local)
    with pytest.raises(ValueError, match="Re-import"):
        rerun_package(imported, out)
    import_table(imported, 1)
    with pytest.raises(ValueError, match="differ"):
        rerun_package(imported, out)
    import_table(imported, 7)
    assert not rerun_package(imported, out)["failure_ids"]
    check_summary(out)


def test_relink_restores_only_matching_local_participants(tmp_path):
    from fnirs_flow.execution.group_inputs import GroupInputs
    from fnirs_flow.exporters.package_importer import relink_package_data

    project = tmp_path / "source"
    compiled = project / "compiled"
    write_package_inputs(compiled)
    data = tmp_path / "dataset"
    data.mkdir()
    participants = data / "participants.tsv"
    original = "participant_id\tinclude\nsub-01\t1\nsub-02\t0\n"
    participants.write_text(original)
    metadata = dict(path="participants.tsv", table_kind="participant", uri="external-data://demo/participants.tsv")
    manifest = dict(local_root=str(data), dataset_id="demo", subject_session_runs=[], metadata_tables=[metadata])
    (compiled / "data_manifest.json").write_text(json.dumps(manifest))
    table = read_participant_table(participants)
    write_participant_table_artifacts(table, compiled)
    package = export_package(project, tmp_path / "cohort.zip")
    imported = tmp_path / "imported"
    import_package(package, imported)
    participants.write_text(original.replace("02\t0", "02\t1"))
    with pytest.raises(ValueError, match="differ"):
        relink_package_data(imported, data)
    assert not (imported / "participant_table.snapshot").exists()
    participants.write_text(original)
    relink_package_data(imported, data)
    assert GroupInputs.read(imported).table.rows == table.rows
