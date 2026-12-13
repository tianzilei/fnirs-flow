"""Execution-scope contracts: project atoms, group dispatch, attempt ownership."""

from __future__ import annotations

import json

from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from tests.package_inputs import write_package_inputs


def _write_compiled_project(tmp_path, dag, runs):
    compiled = tmp_path / "compiled"
    write_package_inputs(compiled)
    (compiled / "plan.json").write_text("{}", encoding="utf-8")
    (compiled / "execution_dag.json").write_text(json.dumps(dag), encoding="utf-8")
    (compiled / "data_manifest.json").write_text(
        json.dumps({"subject_session_runs": runs}),
        encoding="utf-8",
    )
    return compiled


def _missing_runs(tmp_path, count=1):
    return [
        {"subject": f"{index:02d}", "task": "test", "path": str(tmp_path / f"missing-{index}.snirf")}
        for index in range(1, count + 1)
    ]


def test_project_package_export_executes_once_for_multiple_runs(tmp_path):
    dag = {
        "atoms": [
            {
                "atom_id": "export",
                "operation": "package_export",
                "execution_scope": "project",
                "parameters": {},
            }
        ],
        "execution_layers": [["export"]],
        "edges": [],
    }
    _write_compiled_project(tmp_path, dag, _missing_runs(tmp_path, count=3))

    result = ExecutionService().execute(
        ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path), attempt_id="attempt-project")
    )

    project_runs = [run for run in result.run_results if run.run_id == "project"]
    assert len(project_runs) == 1
    assert [atom.status for atom in project_runs[0].atom_results] == ["completed"]
    packages = list((tmp_path / "export").glob("*_package.fnirsflow.zip"))
    assert len(packages) == 1
    import zipfile

    report = tmp_path / "derivatives/reports/methods.txt"
    assert str(report) in result.reports
    assert "3 were skipped" in report.read_text(encoding="utf-8")
    with zipfile.ZipFile(packages[0]) as archive:
        assert archive.read("derivatives/reports/methods.txt") == report.read_bytes()
    assert any(artifact["type"] == "PackageArchive" for artifact in result.artifacts)
    manifest = json.loads((tmp_path / "logs" / "artifact_manifest.json").read_text(encoding="utf-8"))
    assert any(item["artifact_type"] == "PackageArchive" for item in manifest["artifacts"])


def test_project_report_executes_once(tmp_path):
    dag = {
        "atoms": [
            {
                "atom_id": "report",
                "operation": "project_report",
                "execution_scope": "project",
                "parameters": {},
            }
        ],
        "execution_layers": [["report"]],
        "edges": [],
    }
    _write_compiled_project(tmp_path, dag, _missing_runs(tmp_path))

    result = ExecutionService().execute(
        ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path), attempt_id="attempt-report")
    )

    project_run = next(run for run in result.run_results if run.run_id == "project")
    assert [atom.status for atom in project_run.atom_results] == ["completed"]
    assert (tmp_path / "derivatives" / "reports" / "project_report.md").is_file()
    assert (tmp_path / "derivatives" / "reports" / "project_report.json").is_file()
    assert {artifact["type"] for artifact in result.artifacts} >= {
        "ProjectReportMarkdown",
        "ProjectReportJson",
    }
