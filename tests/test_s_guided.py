"""Stale or incomplete guided requests must not advance the analysis."""

import asyncio
from hashlib import sha256
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from fnirs_flow.api.routers import guided_task as api
from tests.test_api_guided_evidence import jobs  # noqa: F401
from tests.test_s_routes import reject


def test_failed_setup_and_preflights_have_no_success_receipt(jobs, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FNIRS_GUIDED_TASK", "0")
    assert asyncio.run(api.guided_task_capability()) == {"enabled": False}
    monkeypatch.setenv("FNIRS_GUIDED_TASK", "1")
    for name in ["read_guided_full_preflight", "start_guided_task", "get_guided_task"]:
        monkeypatch.setattr(api, name, Mock(side_effect=ValueError("invalid state")))
    reject(api.guided_full_preflight("p"), 422)
    reject(api.guided_binding_preflight("p", 1, "a" * 64), 422)
    reject(api.guided_task_start("p", api.GuidedTaskStart(mode="own", revision=1)), 422)
    reject(api.guided_bind("p", NS(revision=1)), 422)
    jobs.create.assert_not_called()


def test_preparation_conflict_and_missing_binding(jobs, monkeypatch):  # noqa: F811
    unbound = api.GuidedTaskDataUnboundError({"action": "bind_task_data"})
    for error, status, code in [
        (unbound, 409, "TASK_DATA_UNBOUND"),
        (api.ProjectRevisionConflictError(3, 2), 409, "PROJECT_REVISION_CONFLICT"),
        (api.ProjectBundleCapacityError("large"), 507, None),
        (OSError("full"), 422, None),
    ]:
        monkeypatch.setattr(api, "prepare_guided_task", Mock(side_effect=error))
        reject(api.guided_prepare("p", NS(record_id="r")), status, code)
    monkeypatch.setattr(api, "read_prepared_task", Mock(side_effect=[unbound, OSError()]))
    for reason in ("TASK_DATA_UNBOUND", "TASK_CONFIRMATION_STALE"):
        reject(api.guided_preparation("p", 1, "a" * 64), 409, reason)
    monkeypatch.setattr(api, "confirm_task_with_revision", Mock(side_effect=unbound))
    reject(api.guided_confirm("p", None), 409, "TASK_DATA_UNBOUND")
    jobs.create.assert_not_called()


def test_preview_and_formal_failures_never_schedule_another_job(jobs, monkeypatch):  # noqa: F811
    jobs.find_submission.return_value = None
    monkeypatch.setattr(api, "_guided_store_and_revision", lambda pid: (None, 2))
    req = api.TaskPreviewRequest(record_id="r", idempotency_key="key", confirmation_id="approved")
    for error, status, code in [
        (api.TaskSubmissionConflict(), 409, "TASK_SUBMISSION_CONFLICT"),
        (api.GuidedTaskDataUnboundError({}), 409, "TASK_DATA_UNBOUND"),
        (api.StaleCompiledPlanError("stale"), 409, None),
        (ValueError("bad input"), 422, None),
    ]:
        monkeypatch.setattr(api, "check_confirmation", Mock(side_effect=error))
        reject(api.guided_preview_start("p", req), status, code)
    monkeypatch.setattr(api, "check_confirmation", Mock(side_effect=api.TaskSubmissionConflict()))
    reject(
        api.guided_run("p", NS(preview_id="preview", confirmation_id="approved", idempotency_key="key")),
        409,
        "TASK_SUBMISSION_CONFLICT",
    )
    jobs.create.assert_not_called()


def test_artifact_and_timeline_require_completed_bytes(jobs, monkeypatch, tmp_path):  # noqa: F811
    jobs.preview_output_dir.return_value = tmp_path
    path = tmp_path / api.TIMELINE_ARTIFACT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"not a timeline")
    item = NS(relative_path=api.TIMELINE_ARTIFACT, checksum=sha256(path.read_bytes()).hexdigest())
    approved = NS(
        confirmation_id="id",
        submission_scope="preview:r",
        status="completed",
        result=NS(runs=[NS(run_id="r", artifacts=[item])]),
    )
    jobs.get.return_value = approved
    jobs.list.return_value = [approved, NS(confirmation_id="")]
    jobs.describe_preview.return_value = {"record_id": "r"}
    assert asyncio.run(api.guided_preview_list("p")) == [{"record_id": "r"}]
    result = asyncio.run(api.guided_preview_artifact("p", "run", api.TIMELINE_ARTIFACT))
    assert result.path == path and result.filename == path.name
    reject(api.guided_preview_timeline("p", "run", 0, None, 0), 422)
    store = Mock()
    store.get_run_package_dir.return_value = tmp_path / "archive"
    monkeypatch.setattr(api, "_guided_store", lambda pid: store)
    monkeypatch.setattr(
        api, "read_export_package_response", AsyncMock(return_value=NS(package_path=str(tmp_path / "other.zip")))
    )
    reject(api.guided_export_download("p", "run"), 404)
