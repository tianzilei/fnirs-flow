"""Orchestration-level regressions for continue_on_failure."""

from __future__ import annotations

from fnirs_flow.execution.engine import RunContext, _build_run_id
from fnirs_flow.execution.models import ExecutionRequest, RunExecutionResult
from fnirs_flow.execution.orchestrator_impl import ExecutionService


def test_run_id_rejects_path_like_entities():
    for field in ("subject", "session", "task", "run"):
        row = {field: "../../escape"}
        try:
            _build_run_id(row)
        except ValueError as exc:
            assert field in str(exc)
        else:  # pragma: no cover - assertion helper
            raise AssertionError(f"{field} was accepted")


def test_run_id_uses_plain_bids_labels():
    assert _build_run_id({"subject": "01", "session": "pre", "task": "tapping", "run": "02"}) == (
        "sub-01_ses-pre_task-tapping_run-02"
    )


def test_no_continue_on_failure_skips_remaining_runs(monkeypatch, tmp_path):
    service = ExecutionService()
    runs = [
        RunContext(run_id="run-1", data_path=str(tmp_path / "a.snirf")),
        RunContext(run_id="run-2", data_path=str(tmp_path / "b.snirf")),
    ]
    monkeypatch.setattr(service, "_load_plan", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_load_dag", lambda *_args, **_kwargs: {"atoms": []})
    monkeypatch.setattr(service, "_resolve_runs", lambda *_args, **_kwargs: runs)

    executed: list[str] = []

    def fake_execute(run_ctx, *_args, **_kwargs):
        executed.append(run_ctx.run_id)
        return RunExecutionResult(
            run_id=run_ctx.run_id,
            status="failed",
            failed_error_code="TEST_FAILURE",
            failed_error="boom",
        )

    monkeypatch.setattr(service.run_executor, "execute", fake_execute)
    request = ExecutionRequest(
        project_dir=str(tmp_path),
        outdir=str(tmp_path / "out"),
        continue_on_failure=False,
    )

    result = service._execute_impl(request)

    assert executed == ["run-1"]
    assert [run.status for run in result.run_results] == ["failed", "skipped"]


def test_group_scope_wrapper_does_not_recurse_on_legacy_dag(tmp_path):
    assert ExecutionService()._execute_group_scope_atoms({}, tmp_path) == []


def test_blocked_group_design_marks_the_attempt_failed(monkeypatch, tmp_path):
    from fnirs_flow.execution.group_executor import GroupDesignBlockedError

    service = ExecutionService()
    runs = [RunContext(run_id="run-1", data_path=str(tmp_path / "a.snirf"))]
    monkeypatch.setattr(service, "_load_plan", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(service, "_load_dag", lambda *_args, **_kwargs: {"atoms": []})
    monkeypatch.setattr(service, "_resolve_runs", lambda *_args, **_kwargs: runs)
    monkeypatch.setattr(
        service.run_executor,
        "execute",
        lambda run_ctx, *_args, **_kwargs: RunExecutionResult(run_id=run_ctx.run_id, status="completed"),
    )

    def _blocked(*_args, **_kwargs):
        raise GroupDesignBlockedError("group_design", "design_type=bogus")

    monkeypatch.setattr(service.group_executor, "generate_summary", _blocked)
    request = ExecutionRequest(project_dir=str(tmp_path), outdir=str(tmp_path / "out"))

    result = service._execute_impl(request)

    assert result.failed_runs == 1
    assert result.failure_ids == ["group_design_blocked"]
    group_run = next(run for run in result.run_results if run.run_id == "group")
    assert group_run.status == "failed"
    assert group_run.failed_error_code == "GROUP_DESIGN_BLOCKED"
