"""Execution-scope contracts: project atoms, group dispatch, attempt ownership."""

from __future__ import annotations

import json

import numpy as np

from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import ExecutionRequest, RunExecutionResult
from fnirs_flow.execution.orchestrator_impl import ExecutionService


def _write_compiled_project(tmp_path, dag, runs):
    compiled = tmp_path / "compiled"
    compiled.mkdir(parents=True, exist_ok=True)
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


def test_unsupported_project_atom_fails_closed_without_being_skipped(tmp_path):
    dag = {
        "atoms": [
            {
                "atom_id": "mystery",
                "operation": "mystery_project_operation",
                "execution_scope": "project",
                "parameters": {},
            }
        ],
        "execution_layers": [["mystery"]],
        "edges": [],
    }
    _write_compiled_project(tmp_path, dag, _missing_runs(tmp_path))

    result = ExecutionService().execute(
        ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path), attempt_id="attempt-unsupported")
    )

    project_run = next(run for run in result.run_results if run.run_id == "project")
    atom = project_run.atom_results[0]
    assert atom.status == "failed"
    assert atom.error_code == "PROJECT_EXECUTION_VALIDATION_ERROR"
    assert "UNSUPPORTED_EXECUTION_SCOPE" in (atom.error or "")
    assert result.failed_runs == 1
    assert "project" in result.failure_ids
    failures = json.loads((tmp_path / "logs" / "failure_manifest.json").read_text(encoding="utf-8"))
    assert [(item["run"], item["atom_id"]) for item in failures] == [("project", "mystery")]


def test_group_executor_dispatches_registered_group_atoms(tmp_path):
    participants = tmp_path / "participants.tsv"
    participants.write_text(
        "participant_id\tinclude\tgroup\tsite\nsub-01\t1\tcontrol\tsite_A\n",
        encoding="utf-8",
    )
    lme_rng = np.random.default_rng(19)
    lme_groups = np.repeat(["s1", "s2", "s3", "s4"], 6)
    lme_x = lme_rng.normal(size=24)
    lme_y = 1.2 * lme_x + np.repeat(lme_rng.normal(0, 0.4, 4), 6) + lme_rng.normal(0, 0.1, 24)
    dag = {
        "atoms": [
            {
                "atom_id": "participants",
                "operation": "participant_table_input",
                "execution_scope": "group",
                "parameters": {"path": str(participants)},
            },
            {
                "atom_id": "join",
                "operation": "participant_metadata_join",
                "execution_scope": "group",
                "parameters": {"subjects": ["sub-01"]},
            },
            {
                "atom_id": "combat",
                "operation": "combat_harmonization",
                "execution_scope": "group",
                "parameters": {
                    "data": [[1.0, 2.0, 3.0, 4.0], [4.0, 3.0, 2.0, 1.0]],
                    "batch": ["site_A", "site_A", "site_B", "site_B"],
                },
            },
            {
                "atom_id": "lme",
                "operation": "linear_mixed_effects_glm",
                "execution_scope": "group",
                "parameters": {
                    "X": lme_x[:, None].tolist(),
                    "y": lme_y.tolist(),
                    "groups": lme_groups.tolist(),
                },
            },
            {
                "atom_id": "site",
                "operation": "site_covariate_glm",
                "execution_scope": "group",
                "parameters": {"X": [[0.0], [0.0], [1.0], [1.0]], "y": [0.0, 1.0, 0.0, 1.0]},
            },
            {
                "atom_id": "summary",
                "operation": "group_summary",
                "execution_scope": "group",
                "parameters": {},
            },
            {
                "atom_id": "glm-spm",
                "operation": "group_glm_nirs_spm",
                "execution_scope": "group",
                "parameters": {},
            },
        ],
        "execution_layers": [["participants"], ["join"], ["combat"], ["lme"], ["site"], ["summary"], ["glm-spm"]],
        "edges": [
            {"source": "participants", "target": "join"},
        ],
    }

    results = ExecutionService().group_executor.execute_atoms(dag, tmp_path)

    assert [result.status for result in results] == ["completed"] * 7, [
        (result.atom_id, result.error) for result in results
    ]
    join_result = next(result for result in results if result.atom_id == "join")
    assert join_result.output_handles["type"] == "ParticipantJoinReport"
    assert join_result.output_handles["matched_subjects"] == ["sub-01"]
    combat_result = next(result for result in results if result.atom_id == "combat")
    assert combat_result.output_handles["type"] == "ndarray"
    assert combat_result.output_handles["shape"] == [2, 4]
    summary_result = next(result for result in results if result.atom_id == "summary")
    assert summary_result.output_handles["status"] == "deferred_to_group_summary"


def test_group_parameter_type_error_is_isolated(tmp_path, monkeypatch):
    service = ExecutionService()
    dag = {
        "atoms": [
            {
                "atom_id": "bad-group",
                "operation": "group_design_matrix",
                "execution_scope": "group",
                "parameters": [1, 2],
            }
        ],
        "execution_layers": [["bad-group"]],
        "edges": [],
    }
    monkeypatch.setattr(service, "_load_plan", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_load_dag", lambda *_args, **_kwargs: dag)
    monkeypatch.setattr(
        service,
        "_resolve_runs",
        lambda *_args, **_kwargs: [RunContext(run_id="run-1", data_path="")],
    )
    monkeypatch.setattr(
        service.run_executor,
        "execute",
        lambda run_ctx, *_args, **_kwargs: RunExecutionResult(run_id=run_ctx.run_id, status="completed"),
    )

    result = service._execute_impl(ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path / "out")))

    assert result.run_results[0].status == "completed"
    group_run = next(run for run in result.run_results if run.run_id == "group")
    group_atom = group_run.atom_results[0]
    assert group_atom.status == "failed"
    assert group_atom.error_code == "GROUP_EXECUTION_VALIDATION_ERROR"
    assert result.failed_runs == 1


def test_legacy_empty_dag_does_not_recurse(tmp_path, monkeypatch):
    service = ExecutionService()
    monkeypatch.setattr(service, "_load_plan", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_load_dag", lambda *_args, **_kwargs: {"nodes": []})
    monkeypatch.setattr(
        service,
        "_resolve_runs",
        lambda *_args, **_kwargs: [RunContext(run_id="run-1", data_path="")],
    )
    monkeypatch.setattr(
        service.run_executor,
        "execute",
        lambda run_ctx, *_args, **_kwargs: RunExecutionResult(run_id=run_ctx.run_id, status="completed"),
    )

    result = service._execute_impl(ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path / "out")))

    assert result.total_runs == 1
    assert [run.status for run in result.run_results] == ["completed"]


def test_reused_outdir_does_not_register_previous_group_artifacts(tmp_path):
    group_dir = tmp_path / "derivatives" / "group"
    group_dir.mkdir(parents=True)
    stale = group_dir / "group_summary.csv"
    stale.write_text("roi,mean_beta\nROI-1,0.5\n", encoding="utf-8")
    dag = {"atoms": [], "execution_layers": [], "edges": []}
    _write_compiled_project(tmp_path, dag, _missing_runs(tmp_path))

    result = ExecutionService().execute(
        ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path), attempt_id="attempt-reuse")
    )

    assert not stale.exists()
    assert not any(artifact["type"] == "GroupSummaryTable" for artifact in result.artifacts)
    manifest = json.loads((tmp_path / "logs" / "artifact_manifest.json").read_text(encoding="utf-8"))
    assert not any(item["artifact_type"] == "GroupSummaryTable" for item in manifest["artifacts"])
