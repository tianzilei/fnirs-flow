"""Failure, skipped-run and repeat-execution contracts across entry points."""

import argparse
import json

import pytest

from fnirs_flow.api.jobs import ExecutionJobManager
from fnirs_flow.application.models import ExecuteResult, ExecutionJobRead
from fnirs_flow.cli_commands import cmd_rerun
from fnirs_flow.execution.batch import run_batch
from fnirs_flow.execution.engine import DryRunResult, RunContext
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.exporters.package_importer import rerun_package
from fnirs_flow.exporters.reportlets import generate_project_report


@pytest.mark.parametrize("confirmation, preview", [("", False), ("approved", False), ("approved", True)])
def test_failed_execution_is_never_completed(confirmation, preview):
    job = ExecutionJobRead(
        project_id="p", attempt_id="attempt", created_at="test", status="running", confirmation_id=confirmation
    )
    result = ExecuteResult(total_runs=1, successful=0, failed=1, failure_ids=["sub-01"])
    ExecutionJobManager._complete(job, result, preview=preview)
    assert job.status == "failed"


def test_all_skipped_cli_fails_and_repeat_finds_original_plan(tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    for name, doc in {
        "plan": {},
        "execution_dag": {"atoms": [{"atom_id": "od", "operation": "optical_density", "execution_scope": "run"}]},
        "data_manifest": {
            "local_root": str(data),
            "dataset_id": "example",
            "subject_session_runs": [{"subject": "01", "relative_path": "missing.snirf"}],
        },
    }.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(doc))
    assert cmd_rerun(argparse.Namespace(package_dir=tmp_path, outdir=None)) == 1
    assert "Skipped:" in capsys.readouterr().out
    assert rerun_package(tmp_path)["skipped_runs"] == 1


def test_stop_on_failure_applies_to_callback_results():
    def fail_run(ctx):
        ctx.status = "failed"

    planned = DryRunResult(total_runs=2, planned_runs=[RunContext(run_id=n) for n in ("a", "b")])
    result = run_batch(planned, execute_fn=fail_run, continue_on_failure=False)
    assert result.summary()["failure_ids"] == ["a"]


def test_timeout_is_distinct_from_io_error(tmp_path):
    class Host:
        def _check_cancelled(self):
            pass

        def _execute_dag(self, *args, **kwargs):
            raise TimeoutError("timeout")

    data = tmp_path / "input"
    data.touch()
    result = RunExecutor(Host()).execute(RunContext(run_id="run", data_path=str(data)), {}, {}, tmp_path)
    assert result.failed_error_code == "EXECUTION_TIMEOUT"


def test_report_counts_skipped_runs(tmp_path):
    report = generate_project_report([dict(run_id="s1", status="skipped")], [], tmp_path)
    assert "Skipped:** 1" in report.read_text().split("## Summary")[1].split("## Runs")[0]
