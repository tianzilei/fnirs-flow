"""Boundaries between guided choices, queued previews, and formal projects."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Event

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.jobs import ExecutionJobManager
from fnirs_flow.api.models import ExecuteResult, ExecutionJobRead
from fnirs_flow.application import guided_task, task_confirmation
from fnirs_flow.application.errors import ProjectRevisionConflictError
from fnirs_flow.application.guided_task import GuidedTaskChoice, GuidedTaskStart
from fnirs_flow.application.project_use_cases import (
    ProjectStore,
    compile_project_flow,
    discover_project_data,
    get_project_status,
)
from fnirs_flow.application.task_preview import TaskPreviewScope, first_level_dag, prepare_task_preview
from fnirs_flow.execution.errors import ExecutionCancelledError

_RECORD = "sub-01_task-test"


@pytest.fixture()
def prepared(tmp_path, monkeypatch):
    data = tmp_path / "dataset" / "sub-01" / "nirs"
    data.mkdir(parents=True)
    (data / "sub-01_task-test_nirs.snirf").write_bytes(b"placeholder")
    events = data / "sub-01_task-test_events.tsv"
    events.write_text("onset\tduration\ttrial_type\n0\t1\ttask\n1\t1\tcontrol\n", encoding="utf-8")
    store = ProjectStore(tmp_path / "projects")
    project = store.create("Task", data_root=str(tmp_path / "dataset"))
    guided_task.start_guided_task(store, project.id, GuidedTaskStart(mode="own", revision=project.revision))
    discover_project_data(store, project.id, "project-local-data")

    def inspect(state, *_args):
        state.event_counts = {"task": 1, "control": 1}
        state.short_channels = 0

    monkeypatch.setattr(guided_task, "_inspect_record", inspect)
    return store, project.id, events


def _choice(store, project_id, **changes):
    state = guided_task.get_guided_task(store, project_id, _RECORD)
    values = {
        "record_id": _RECORD, "positive": "task", "negative": "control",
        "short_channel": "omit", "omission_reason": "No short channels", "revision": state.revision,
    }
    return GuidedTaskChoice.model_validate({**values, **changes})


def _prepare(store, project_id):
    guided_task.configure_guided_task(store, project_id, _choice(store, project_id))
    compile_project_flow(store, project_id)
    return prepare_task_preview(store, project_id, _RECORD)


def test_unbound_preflight_returns_concrete_bind_request(tmp_path, monkeypatch):
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    project = store.create("Unbound guided task")
    guided_task.start_guided_task(store, project.id, GuidedTaskStart(mode="own", revision=project.revision))
    monkeypatch.setattr(api_module, "_store", store)
    path = f"/api/projects/{project.id}/guided-task"
    response = TestClient(api_module.app).get(path, params={"record_id": _RECORD})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "TASK_DATA_UNBOUND"
    assert detail["next_request"] == {
        "action": "bind_task_data", "method": "POST", "path": f"{path}/bind",
        "body": {"revision": store.get(project.id).revision},
    }
    plan = TestClient(api_module.app).get(f"{path}/plan")
    assert plan.status_code == 409 and plan.json()["detail"] == detail


def test_unavailable_preflight_record_returns_read_only_record_lookup(prepared, monkeypatch):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    monkeypatch.setattr(api_module, "_store", store)
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task"
    revision = store.get(project_id).revision
    failed = client.get(path, params={"record_id": "sub--test"})
    assert failed.status_code == 422
    detail = failed.json()["detail"]
    assert detail["code"] == "TASK_RECORD_UNAVAILABLE"
    assert detail["record_id"] == "sub--test" and detail["recoverable"] is True
    request = detail["next_request"]
    assert request == {"action": "read_task_state", "method": "GET", "path": path, "arguments": {}}

    records = client.get(request["path"], params=request["arguments"]).json()["records"]
    assert [record["record_id"] for record in records] == [_RECORD]
    accepted = client.get(path, params={"record_id": records[0]["record_id"]})
    assert accepted.status_code == 200 and accepted.json()["record_id"] == _RECORD
    assert accepted.json()["next_request"]["action"] == "prepare_task"
    assert store.get(project_id).revision == revision


def test_batch_preflight_preserves_order_and_single_record_evidence(prepared, monkeypatch):
    import fnirs_flow.api.app as api_module

    store, project_id, events = prepared
    monkeypatch.setattr(api_module, "_store", store)
    second = events.parents[2] / "sub-02" / "nirs"
    second.mkdir(parents=True)
    (second / "sub-02_task-test_nirs.snirf").write_bytes(b"placeholder")
    (second / "sub-02_task-test_events.tsv").write_bytes(events.read_bytes())
    discover_project_data(store, project_id, "project-local-data")
    revision = store.get(project_id).revision
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task"
    record_ids = ["sub-02_task-test", _RECORD]

    response = client.get(path, params={"record_ids": record_ids})
    assert response.status_code == 200, response.text
    batch = response.json()
    assert batch["project_id"] == project_id and batch["revision"] == revision
    assert [record["record_id"] for record in batch["inspections"]] == record_ids
    for inspection in batch["inspections"]:
        single = client.get(path, params={"record_id": inspection["record_id"]}).json()
        assert inspection == {key: single[key] for key in inspection}
        assert single["next_request"]["action"] == "prepare_task"

    duplicate = client.get(path, params={"record_ids": [_RECORD, _RECORD]})
    assert duplicate.status_code == 422
    invalid = client.get(path, params={"record_ids": [_RECORD, "unknown"]})
    assert invalid.status_code == 422 and "inspections" not in invalid.json()
    assert invalid.json()["detail"]["code"] == "TASK_RECORD_UNAVAILABLE"
    assert store.get(project_id).revision == revision


@pytest.mark.parametrize("scope", ["batch", "combined", "single"])
def test_preflight_rejects_project_revision_change(prepared, monkeypatch, scope):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    monkeypatch.setattr(api_module, "_store", store)

    def inspect_and_advance(*args):
        store.update_state(project_id, step="updated-during-preflight")

    monkeypatch.setattr(guided_task, "_inspect_record", inspect_and_advance)
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task"
    if scope == "combined":
        response = client.get(f"{path}/read/v1/preflight")
    elif scope == "batch":
        response = client.get(path, params={"record_ids": [_RECORD]})
    else:
        response = client.get(path, params={"record_id": _RECORD})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "PROJECT_REVISION_CONFLICT"
    assert "inspections" not in response.json() and "batch_preflight" not in response.json()


def test_guided_task_recovers_from_stale_initial_start_revision(tmp_path, monkeypatch):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.guided_writes import guided_write_sha256

    store = ProjectStore(tmp_path)
    project = store.create("Pending guided task")
    monkeypatch.setattr(api_module, "_store", store)
    client = TestClient(api_module.app)
    path = f"/api/projects/{project.id}/guided-task"
    stale = client.post(path, json={"mode": "own", "revision": project.revision - 1})
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "PROJECT_REVISION_CONFLICT"
    current = client.get(stale.json()["detail"]["next_request"]["path"]).json()
    assert not current["active"]
    start = current["next_request"]
    assert start == {
        "action": "start_guided_task", "method": "POST", "path": path,
        "body": {"revision": project.revision}, "required_fields": ["mode"],
    }
    body = {**start["body"], "mode": "own"}
    response = client.post(start["path"], json=body)
    assert response.status_code == 200, response.text
    assert response.json()["next_request"]["action"] == "bind_task_data"
    assert response.json()["guided_write_sha256"] == guided_write_sha256(project.id, "start_guided_task", body)
    assert client.get(path).json() == response.json()


def test_guided_submission_validation_does_not_echo_rejected_input(tmp_path, monkeypatch):
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    project = store.create("Submission validation")
    monkeypatch.setattr(api_module, "_store", store)
    path = f"/api/projects/{project.id}/guided-task/runs"
    key = "private submission key " * 1200
    response = TestClient(api_module.app).post(path, json={"idempotency_key": key})
    assert response.status_code == 422
    assert len(response.content) < 1024 and "private submission key" not in response.text
    assert any(row["loc"] == ["body", "idempotency_key"] for row in response.json()["detail"])
    assert store.get(project.id).revision == project.revision


def test_guided_action_catalog_exposes_scoped_native_tools(monkeypatch):
    from fnirs_flow.api.app import app

    client = TestClient(app)
    result = client.get("/api/guided-task/actions")
    assert result.status_code == 200 and result.json()["enabled"]
    actions = {entry["tool"]["function"]["name"]: entry for entry in result.json()["actions"]}
    assert len(actions) == 17
    assert actions["bind_task_data"]["http"]["arguments"]["body"] == ["revision"]
    bind_parameters = actions["bind_task_data"]["tool"]["function"]["parameters"]
    assert list(bind_parameters["properties"]) == bind_parameters["required"] == ["revision"]
    assert bind_parameters["additionalProperties"] is False
    prepare_parameters = actions["prepare_task"]["tool"]["function"]["parameters"]
    assert prepare_parameters["additionalProperties"] is False
    assert set(prepare_parameters["properties"]) == {
        "record_id", "positive", "negative", "short_channel", "omission_reason", "revision", "view",
    }
    confirmation_parameters = actions["confirm_task"]["tool"]["function"]["parameters"]
    assert confirmation_parameters["additionalProperties"] is False
    assert set(confirmation_parameters["properties"]) == {
        "plan_id", "approved_by", "preview_record_id", "formal_record_ids", "view",
    }
    for name, scope_field in (("start_preview", "record_id"), ("start_formal", "preview_id")):
        action = actions[name]
        parameters = action["tool"]["function"]["parameters"]
        body_fields = {"confirmation_id", "idempotency_key", scope_field}
        assert set(action["http"]["arguments"]["body"]) == set(parameters["required"]) == body_fields
        assert set(parameters["properties"]) == body_fields | {"view"}
        assert parameters["additionalProperties"] is False
        assert parameters["properties"]["idempotency_key"] == {
            "minLength": 1, "maxLength": 200, "type": "string",
        }
    assert actions["read_preview"]["http"]["arguments"]["path"] == ["attempt_id"]
    for name in ("read_preview", "read_formal"):
        scoped = client.get("/api/guided-task/actions", params={"only": name}).json()
        assert scoped["status_wait_max_seconds"] == 5
        assert "wait_seconds" not in actions[name]["http"]["arguments"]["query"]
        (action,) = scoped["actions"]
        assert "wait_seconds" in action["http"]["arguments"]["query"]
        wait = action["tool"]["function"]["parameters"]["properties"]["wait_seconds"]
        assert (wait["minimum"], wait["maximum"], wait["default"]) == (0, 5, 0)
        route = action["http"]["path"].format(project_id="absent", attempt_id="absent")
        assert client.get(route, params={"wait_seconds": 6}).status_code == 422
    assert actions["recover_submission"]["http"]["arguments"]["query"] == ["idempotency_key", "view"]
    assert actions["export_formal"]["http"]["arguments"]["body"] == ["run_id"]
    assert actions["read_export"]["http"]["method"] == "GET"
    assert actions["read_export"]["http"]["arguments"]["query"] == ["run_id"]
    for name in ("export_formal", "read_export"):
        parameters = actions[name]["tool"]["function"]["parameters"]
        assert parameters["additionalProperties"] is False
        assert list(parameters["properties"]) == parameters["required"] == ["run_id"]
    assert actions["archive_formal"]["http"]["arguments"]["path"] == ["attempt_id"]
    for name in (
        "prepare_task", "read_task_plan", "confirm_task", "read_confirmation", "start_preview", "read_preview",
        "start_formal", "read_formal", "recover_submission",
    ):
        assert "view" in actions[name]["http"]["arguments"]["query"]
        assert actions[name]["tool"]["function"]["parameters"]["properties"]["view"]["enum"] == ["full", "receipt"]
    for name in ("read_task_plan", "read_confirmation"):
        assert actions[name]["http"]["method"] == "GET"
        assert actions[name]["tool"]["function"]["parameters"]["required"] == []
    assert actions["read_task_history"]["http"]["method"] == "GET"
    assert actions["read_task_history"]["http"]["arguments"]["query"] == ["before"]
    for action in actions.values():
        target = action["http"]
        assert target["method"].lower() in app.openapi()["paths"][target["path"]]
    limited = client.get("/api/guided-task/actions", params={"only": "confirm_task"})
    assert limited.json() == {"enabled": True, "actions": [actions["confirm_task"]]}
    assert client.get("/api/guided-task/actions", params={"only": "unknown"}).json() == {
        "enabled": True, "actions": [],
    }
    monkeypatch.setenv("FNIRS_GUIDED_TASK", "0")
    assert client.get("/api/guided-task/actions").json() == {"enabled": False, "actions": []}


def test_guided_history_uses_saved_snapshots_and_project_scoped_paging(prepared, monkeypatch):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    guided_task.configure_guided_task(store, project_id, _choice(store, project_id))
    earlier = store.create_snapshot(project_id)
    guided_task.configure_guided_task(
        store, project_id, _choice(store, project_id, positive="control", negative="task"),
    )
    later = store.create_snapshot(project_id)
    assert earlier is not None and later is not None
    other = store.create("Separate project")
    revision = store.get(project_id).revision

    manager = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", manager)
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task/history"

    def remember(
        index, *, snapshot_id="", preview=None, formal=True, owner=project_id, partial=False, record_prefix="record-",
    ):
        attempt = f"attempt-{index:02d}"
        prefix = f"/api/projects/{owner}"
        route = "guided-task/previews" if preview else "attempts"
        result = None
        if snapshot_id:
            result = ExecuteResult(
                total_runs=5, successful=4 if partial else 5, failed=int(partial),
                runs=[
                    {"run_id": f"{record_prefix}{number}",
                     "status": "failed" if partial and number == 5 else "completed"}
                    for number in range(1, 6)
                ],
            )
        job = ExecutionJobRead(
            attempt_id=attempt, project_id=owner, confirmation_id=f"approved-{index}" if formal else "",
            submission_scope=f"preview:{_RECORD}" if preview else "formal:attempt-01" if formal else "",
            submission_digest="not-for-history", snapshot_id=snapshot_id,
            status="partial" if partial else "completed" if snapshot_id or preview else "queued",
            status_url=f"{prefix}/{route}/{attempt}", created_at=f"2026-12-05T00:00:{index:02d}+00:00",
            completed_at="2026-12-05T00:01:00+00:00" if snapshot_id else "",
            result=result,
        )
        manager._remember(job, preview)
        return attempt

    try:
        assert client.get(path).json() == {"project_id": project_id, "attempts": [], "next_before": None}
        old_attempt = remember(0, snapshot_id=earlier.snapshot_id)
        preview_attempt = remember(1, preview=TaskPreviewScope(
            record_id=_RECORD, revision=1, input_seal="input", compiled_seal="compiled",
            positive="control", negative="task", short_channel="omit",
        ))
        new_attempt = remember(2, snapshot_id=later.snapshot_id)
        for index in range(3, 7):
            remember(index)
        partial_attempt = remember(7, snapshot_id=later.snapshot_id, partial=True)
        remember(8, formal=False)
        foreign = remember(9, owner=other.id)

        raw = client.get(path)
        assert "not-for-history" not in raw.text
        first = raw.json()
        assert [row["attempt_id"] for row in first["attempts"]] == [f"attempt-{n:02d}" for n in range(7, 1, -1)]
        recent = first["attempts"][-1]
        assert recent["attempt_id"] == new_attempt and recent["snapshot_design"]["positive"] == "control"
        assert recent["snapshot_id"] == later.snapshot_id and recent["preview_id"] == preview_attempt
        assert recent["total_runs"] == recent["successful"] == 5 and recent["failed"] == 0
        assert recent["completed_record_ids"] == [f"record-{number}" for number in range(1, 6)]
        assert recent["completed_at"] == "2026-12-05T00:01:00+00:00"
        assert recent["short_channel_completed"] is None
        partial = first["attempts"][0]
        assert partial["attempt_id"] == partial_attempt and partial["status"] == "partial"
        assert partial["total_runs"] == 5 and partial["failed"] == 1
        assert partial["completed_record_ids"] == [f"record-{number}" for number in range(1, 5)]
        assert first["attempts"][1]["snapshot_design"] is None
        assert first["next_before"] == new_attempt

        remember(10)
        next_page = client.get(path, params={"before": first["next_before"]}).json()
        assert next_page["next_before"] is None
        preview, previous = next_page["attempts"]
        assert preview["attempt_id"] == preview_attempt and preview["kind"] == "preview"
        assert preview["preview"]["positive"] == "control" and preview["snapshot_design"] is None
        assert previous["attempt_id"] == old_attempt and previous["kind"] == "formal"
        assert previous["snapshot_id"] == earlier.snapshot_id
        assert previous["snapshot_design"] == {
            "record_id": _RECORD, "positive": "task", "negative": "control", "short_channel": "omit",
            "conditions": ["task", "control"], "short_distance_mm": None,
        }
        for entry, action in ((preview, "read_preview"), (partial, "read_formal")):
            read = entry["next_request"]
            assert read == {
                "action": action, "method": "GET", "path": entry["status_url"],
                "arguments": {"attempt_id": entry["attempt_id"], "view": "receipt"},
            }
        for entry in (previous, recent):
            assert entry["next_request"] == {
                "action": "export_formal", "method": "POST",
                "path": f"/api/projects/{project_id}/export-package", "body": {"run_id": entry["attempt_id"]},
            }
        large_attempt = remember(11, snapshot_id=later.snapshot_id, record_prefix="long-recording-label-" * 6)
        large = client.get(path).json()["attempts"][0]
        assert large["attempt_id"] == large_attempt and large["total_runs"] == large["successful"] == 5
        assert large["completed_record_ids"] is None
        assert large["next_request"]["body"] == {"run_id": large_attempt}
        assert client.get(path, params={"before": foreign}).status_code == 404
        assert client.get("/api/projects/unknown/guided-task/history").status_code == 404
        assert store.get(project_id).revision == revision
    finally:
        manager.shutdown()


def test_bound_preflight_recovery_checks_fingerprint_before_inspection(prepared, monkeypatch):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.guided_writes import guided_write_sha256

    store, project_id, events = prepared
    monkeypatch.setattr(api_module, "_store", store)
    root = f"/api/projects/{project_id}/guided-task"
    lookup = f"{root}/read/v1/binding-preflight"
    revision = store.get(project_id).revision
    fingerprint = guided_write_sha256(project_id, "bind_task_data", {"data_path": None, "revision": revision})
    params = {"base_revision": revision, "request_sha256": fingerprint}
    client = TestClient(api_module.app)
    original = guided_task._inspect_record
    inspected = []

    def track(inspection, record, *args):
        inspected.append(record.run_id)
        original(inspection, record, *args)

    monkeypatch.setattr(guided_task, "_inspect_record", track)
    monkeypatch.setattr(guided_task, "_binding_signals_are_self_contained", lambda *args: True)
    waiting = client.get(lookup, params=params)
    assert waiting.status_code == 200 and waiting.headers["X-FNIRS-Guided-Read-Version"] == "1"
    assert waiting.json()["state"]["revision"] == revision and waiting.json()["batch_preflight"] is None
    bound = client.post(f"{root}/bind", json={"revision": revision})
    assert bound.status_code == 200 and bound.json()["revision"] == revision + 1
    wrong = client.get(lookup, params={**params, "request_sha256": "f" * 64})
    assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "TASK_BINDING_MISMATCH"
    assert inspected == []
    batch = client.get(lookup, params=params)
    assert batch.status_code == 200 and batch.json()["state"] == bound.json()
    assert [row["record_id"] for row in batch.json()["batch_preflight"]["inspections"]] == inspected == [_RECORD]
    assert client.get(lookup, params=params).json() == batch.json()
    assert inspected == [_RECORD]

    def edit_during_inspection(*args):
        track(*args)
        store.create_snapshot(project_id)

    monkeypatch.setattr(guided_task, "_inspect_record", edit_during_inspection)
    events.write_text(events.read_text().replace("task", "rest"))
    advanced = client.get(lookup, params=params)
    assert advanced.status_code == 409 and advanced.json()["detail"]["code"] == "PROJECT_REVISION_CONFLICT"
    assert "batch_preflight" not in advanced.json()["detail"]


@pytest.mark.parametrize("input_name", ["events", "snirf"])
def test_binding_replay_checks_input_contents(prepared, monkeypatch, input_name):
    from fnirs_flow.application.guided_writes import guided_write_sha256

    store, project_id, events = prepared
    revision = store.get(project_id).revision
    discover_project_data(store, project_id, "project-local-data", base_revision=revision, guided_bind=True)
    fingerprint = guided_write_sha256(project_id, "bind_task_data", {"data_path": None, "revision": revision})
    binding = revision, fingerprint
    changed = events if input_name == "events" else next(events.parent.glob("*.snirf"))
    original = changed.read_bytes()
    status = changed.stat()
    inspections = []

    def count_input(state, *args):
        inspections.append(changed.read_bytes())
        state.short_channels = len(inspections)

    monkeypatch.setattr(guided_task, "_inspect_record", count_input)
    monkeypatch.setattr(guided_task, "_binding_signals_are_self_contained", lambda *args: True)
    first = guided_task.read_guided_full_preflight(store, project_id, expected_binding=binding)
    assert first.batch_preflight.inspections[0].short_channels == 1
    assert guided_task.read_guided_full_preflight(store, project_id, expected_binding=binding) == first
    updated = original[:-1] + bytes([original[-1] ^ 1])
    changed.write_bytes(updated)
    os.utime(changed, ns=(status.st_atime_ns, status.st_mtime_ns))
    fresh = guided_task.read_guided_full_preflight(store, project_id, expected_binding=binding)
    assert fresh.batch_preflight.inspections[0].short_channels == 2
    assert guided_task.read_guided_full_preflight(store, project_id, expected_binding=binding) == fresh
    assert inspections == [original, updated]


def test_binding_replay_does_not_cache_signals_with_external_dependencies(prepared, monkeypatch):
    from fnirs_flow.application.guided_writes import guided_write_sha256

    h5py = pytest.importorskip("h5py")
    store, project_id, events = prepared
    raw = next(events.parent.glob("*.snirf"))
    with h5py.File(raw, "w") as signal:
        signal["external"] = h5py.ExternalLink("external.h5", "/data")
    revision = store.get(project_id).revision
    discover_project_data(store, project_id, "project-local-data", base_revision=revision, guided_bind=True)
    fingerprint = guided_write_sha256(project_id, "bind_task_data", {"data_path": None, "revision": revision})
    inspected = []
    monkeypatch.setattr(guided_task, "_inspect_record", lambda state, record, *args: inspected.append(record.run_id))
    for _ in range(2):
        report = guided_task.read_guided_full_preflight(store, project_id, expected_binding=(revision, fingerprint))
        assert report.batch_preflight.inspections[0].record_id == _RECORD
    assert inspected == [_RECORD, _RECORD]


def test_prepare_commits_one_revision_and_rolls_back_a_failed_plan(prepared, monkeypatch):
    store, project_id, _ = prepared
    choice = _choice(store, project_id)
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    plan = task_confirmation.prepare_guided_task(store, project_id, choice)
    assert plan.revision == choice.revision + 1 == store.get(project_id).revision
    assert task_confirmation.read_task_plan(store, project_id) == plan
    before = store.get_flow_state(project_id)
    assert before is not None
    dag_path = store.get_output_dir(project_id) / "compiled" / "execution_dag.json"
    original_dag = dag_path.read_bytes()

    replacement = _choice(store, project_id, positive="control", negative="task")
    monkeypatch.setattr(task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1}, 0))
    with pytest.raises(task_confirmation.TaskConfirmationError, match="conditions or short channels"):
        task_confirmation.prepare_guided_task(store, project_id, replacement)

    assert store.get(project_id).revision == plan.revision
    assert store.get_flow_state(project_id) == before
    assert store.get_flow(project_id) == before[0]
    assert dag_path.read_bytes() == original_dag


@pytest.mark.parametrize("view", ["full", "receipt"])
def test_preparation_lookup_returns_only_the_exact_committed_plan(prepared, monkeypatch, view):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.guided_writes import guided_write_sha256

    store, project_id, _ = prepared
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    choice = _choice(store, project_id)
    root = f"/api/projects/{project_id}/guided-task"
    path = f"{root}/read/v1/preparation"
    client = TestClient(api_module.app)
    digest = guided_write_sha256(project_id, "prepare_task", choice.model_dump())
    params = {"base_revision": choice.revision, "request_sha256": digest, "view": view}
    waiting = client.get(path, params=params)
    assert waiting.status_code == 200 and waiting.headers["X-FNIRS-Guided-Read-Version"] == "1"
    assert waiting.json() == {"project_id": project_id, "revision": choice.revision, "status": "pending",
                             "request_sha256": None, "plan": None}
    written = client.post(f"{root}/prepare", params={"view": view}, json=choice.model_dump())
    assert written.status_code == 200
    recovered = client.get(path, params=params)
    assert recovered.status_code == 200 and recovered.json() == {
        "project_id": project_id, "revision": choice.revision + 1, "status": "prepared",
        "request_sha256": digest, "plan": written.json(),
    }
    wrong = client.get(path, params={**params, "request_sha256": "f" * 64})
    assert wrong.status_code == 409 and wrong.json()["detail"]["code"] == "TASK_PREPARATION_MISMATCH"
    assert "plan" not in wrong.json()["detail"]

    original = task_confirmation._read_plan

    def concurrent_edit(*args, **kwargs):
        result = original(*args, **kwargs)
        store.create_snapshot(project_id)
        return result

    monkeypatch.setattr(task_confirmation, "_read_plan", concurrent_edit)
    conflict = client.get(path, params=params)
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "PROJECT_REVISION_CONFLICT"
    assert "plan" not in conflict.json()["detail"]
    advanced = client.get(path, params=params)
    assert advanced.status_code == 409 and advanced.json()["detail"]["code"] == "TASK_PREPARATION_MISMATCH"
    assert store.get(project_id).revision == choice.revision + 2


@pytest.mark.parametrize("view", ["full", "receipt"])
def test_action_receipts_prefill_state_and_leave_scientific_choices_and_authorization_open(prepared, monkeypatch, view):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.application.guided_writes import guided_write_sha256

    store, project_id, events = prepared
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task"
    ready = client.get(path).json()
    assert ready["next_request"] == {
        "action": "read_task_state", "method": "GET", "path": path, "required_fields": ["record_id"],
    }
    stale_revision = client.post(f"{path}/bind", json={"revision": 0})
    assert stale_revision.status_code == 409
    conflict = stale_revision.json()["detail"]
    assert conflict["code"] == "PROJECT_REVISION_CONFLICT" and conflict["current_revision"] == ready["revision"]
    assert conflict["next_request"] == {"action": "read_task_state", "method": "GET", "path": path}
    assert client.get(conflict["next_request"]["path"]).json() == ready
    binding = client.post(f"{path}/bind", json={"revision": ready["revision"]})
    assert binding.status_code == 200
    persisted = client.get(path).json()
    assert persisted == binding.json() and persisted["revision"] == ready["revision"] + 1
    assert persisted["guided_write_sha256"] == guided_write_sha256(
        project_id, "bind_task_data", {"revision": ready["revision"], "data_path": None},
    )
    missing_plan = client.get(f"{path}/plan", params={"view": view})
    assert missing_plan.status_code == 409
    detail = missing_plan.json()["detail"]
    assert detail["code"] == "TASK_PLAN_NOT_PREPARED" and detail["recoverable"]
    assert detail["current_revision"] == persisted["revision"]
    assert detail["next_request"] == persisted["next_request"]
    assert client.get(path).json() == persisted
    inspected = client.get(path, params={"record_id": _RECORD}).json()
    assert inspected["next_request"] == {
        "action": "prepare_task", "method": "POST", "path": f"{path}/prepare",
        "body": {"record_id": _RECORD, "revision": inspected["revision"]},
        "required_fields": ["positive", "negative", "short_channel"],
    }

    params = {"view": "receipt"} if view == "receipt" else {}
    unauthorized = client.post(
        f"{path}/prepare", params=params,
        json={**_choice(store, project_id).model_dump(), "short_distance_mm": 42,
              "retention": ["control"], "retain_conditions": ["control"]},
    )
    assert unauthorized.status_code == 422
    assert {(tuple(item["loc"]), item["type"]) for item in unauthorized.json()["detail"]} == {
        (("body", "short_distance_mm"), "extra_forbidden"),
        (("body", "retention"), "extra_forbidden"),
        (("body", "retain_conditions"), "extra_forbidden"),
    }
    assert store.get(project_id).revision == inspected["revision"]
    assert client.get(path).json()["guided_write_sha256"] == persisted["guided_write_sha256"]
    choice = _choice(store, project_id).model_dump()
    response = client.post(f"{path}/prepare", json=choice, params=params)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert client.get(path).json()["guided_write_sha256"] == guided_write_sha256(project_id, "prepare_task", choice)
    assert plan["next_request"] == {
        "action": "confirm_task", "method": "POST", "path": f"{path}/confirmation",
        "body": {"plan_id": plan["plan_id"], "preview_record_id": _RECORD, "formal_record_ids": [_RECORD]},
        "required_fields": ["approved_by"],
    }
    assert client.get(f"{path}/plan", params=params).json() == plan
    full = client.get(f"{path}/plan").json()
    if view == "receipt":
        assert plan["view"] == "receipt" and plan["details_url"] == f"{path}/plan"
        assert plan == {k: v for k, v in full.items() if k != "input_files"} | {
            "view": "receipt", "details_url": f"{path}/plan",
        }
    else:
        assert plan == full and plan["input_files"]
    assert client.get(f"{path}/confirmation").json()["status"] == "missing"
    missing = client.get(f"{path}/confirmation", params={"view": "receipt"}).json()
    assert missing["status"] == "missing"
    assert missing["confirmation"] is None and missing["next_request"] is None

    authorization = {**plan["next_request"]["body"], "approved_by": "Fixture owner"}
    unsolicited = client.post(
        f"{path}/confirmation", params=params,
        json={**authorization, "execution_plan_sha256": "different", "project_id": "other"},
    )
    assert unsolicited.status_code == 422
    assert {(tuple(item["loc"]), item["type"]) for item in unsolicited.json()["detail"]} == {
        (("body", "execution_plan_sha256"), "extra_forbidden"),
        (("body", "project_id"), "extra_forbidden"),
    }
    assert store.get(project_id).revision == plan["revision"]
    rejected = client.post(
        f"{path}/confirmation", json={**authorization, "formal_record_ids": ["other"]}, params=params,
    )
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "TASK_CONFIRMATION_STALE"
    review_request = rejected.json()["detail"]["next_request"]
    assert review_request == {
        "action": "read_task_plan", "method": "GET", "path": f"{path}/plan", "arguments": {"view": "receipt"},
    }
    review = client.get(review_request["path"], params=review_request["arguments"])
    assert review.status_code == 200 and review.json()["plan_id"] == plan["plan_id"]
    assert store.get(project_id).revision == plan["revision"]
    assert client.get(f"{path}/confirmation").json()["status"] == "missing"
    response = client.post(f"{path}/confirmation", json=authorization, params=params)
    assert response.status_code == 200, response.text
    approval = response.json()
    assert client.get(path).json()["guided_write_sha256"] is None
    confirmation = approval["confirmation"]
    assert confirmation["plan"]["plan_id"] == plan["plan_id"]
    assert "next_request" not in confirmation["plan"]
    assert approval["next_request"]["body"] == {
        "record_id": _RECORD, "confirmation_id": confirmation["confirmation_id"],
    }
    stored = client.get(f"{path}/confirmation").json()
    assert stored["status"] == "current" and stored["confirmation"]["plan"]["input_files"] == full["input_files"]
    assert stored["next_request"] == approval["next_request"]
    current = client.get(f"{path}/confirmation", params={"view": "receipt"}).json()
    assert current["view"] == "receipt" and current["status"] == "current"
    assert current["next_request"] == approval["next_request"]
    assert current["confirmation"]["confirmation_id"] == confirmation["confirmation_id"]
    assert current["confirmation"]["plan"]["plan_id"] == plan["plan_id"]
    assert "input_files" not in current["confirmation"]["plan"]
    assert current["revision"] == stored["revision"] == approval["revision"] == store.get(project_id).revision
    if view == "receipt":
        assert approval["view"] == "receipt" and approval["details_url"] == f"{path}/confirmation"
        assert confirmation["approved_by"] == "Fixture owner"
        assert confirmation["plan"]["formal_record_ids"] == [_RECORD]
        assert confirmation["plan"]["data_sha256"] == plan["data_sha256"]
        assert confirmation["plan"]["execution_plan_sha256"] == plan["execution_plan_sha256"]
        assert "effective_parameters" not in confirmation["plan"]
    else:
        assert confirmation == stored["confirmation"]

    events.write_text("onset\tduration\ttrial_type\n0\t1\ttask\n2\t1\tcontrol\n", encoding="utf-8")
    stale = client.get(f"{path}/confirmation", params={"view": "receipt"}).json()
    assert stale["status"] == "stale" and stale["confirmation"] == current["confirmation"]
    assert stale["next_request"] is None and stale["next_action"] is None
    assert stale["revision"] == store.get(project_id).revision == current["revision"]
    assert client.get(f"{path}/confirmation").json()["next_request"] is None
    unavailable = client.get(f"{path}/plan", params={"view": "receipt"})
    assert unavailable.status_code == 409
    detail = unavailable.json()["detail"]
    assert detail["code"] == "TASK_CONFIRMATION_STALE" and "next_request" not in detail


def test_guided_run_returns_read_only_preview_recovery_under_valid_confirmation(prepared, monkeypatch):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    choice = _choice(store, project_id)
    plan = task_confirmation.prepare_guided_task(store, project_id, choice)
    approval = task_confirmation.confirm_task(store, project_id, task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Fixture owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    ))
    jobs = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", jobs)
    client = TestClient(api_module.app)
    path = f"/api/projects/{project_id}/guided-task"
    request = {"preview_id": "preview-01", "confirmation_id": approval.confirmation_id, "idempotency_key": "formal"}
    read_confirmation = {
        "action": "read_confirmation", "method": "GET", "path": f"{path}/confirmation",
        "arguments": {"view": "receipt"},
    }
    preview_path = f"{path}/previews/preview-01"
    read_preview = {
        "action": "read_preview", "method": "GET", "path": preview_path,
        "arguments": {"attempt_id": "preview-01", "view": "receipt"},
    }
    scope = TaskPreviewScope(
        record_id=_RECORD, revision=plan.revision, input_seal="input", compiled_seal="compiled",
        positive=choice.positive, negative=choice.negative, short_channel=choice.short_channel,
    )
    try:
        for state, confirmation_id, next_request in (
            (None, approval.confirmation_id, read_confirmation),
            ("completed", "other-confirmation", read_confirmation),
            ("running", approval.confirmation_id, read_preview),
            ("failed", approval.confirmation_id, read_preview),
        ):
            if state:
                jobs._remember(ExecutionJobRead(
                    attempt_id="preview-01", project_id=project_id, confirmation_id=confirmation_id,
                    status=state, status_url=preview_path, created_at="now",
                    error="Preview interrupted" if state == "failed" else None,
                ), scope)
            response = client.post(f"{path}/runs", json=request)
            assert response.status_code == 409
            detail = response.json()["detail"]
            assert detail["code"] == "TASK_PREVIEW_REQUIRED"
            assert detail["next_request"] == next_request
            current = client.get(next_request["path"], params={"view": "receipt"}).json()
            assert current["status"] == ("current" if next_request == read_confirmation else state)

        stale = client.post(f"{path}/runs", json={**request, "confirmation_id": "stale"})
        assert stale.status_code == 409
        assert stale.json()["detail"]["code"] == "TASK_CONFIRMATION_STALE"
        assert jobs.list(project_id) == []
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("change_plan", [True, False])
def test_guided_run_rechecks_confirmation_when_revision_changes_before_queueing(prepared, monkeypatch, change_plan):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *_args, **_kwargs: ({"task": 1, "control": 1}, 0),
    )
    choice = _choice(store, project_id)
    plan = task_confirmation.prepare_guided_task(store, project_id, choice)
    approval = task_confirmation.confirm_task(store, project_id, task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Fixture owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    ))
    jobs = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", jobs)
    submitted = []
    monkeypatch.setattr(jobs, "_submit", submitted.append)
    path = f"/api/projects/{project_id}/guided-task"
    preview_id = "approved-preview"
    scope = prepare_task_preview(store, project_id, _RECORD)
    jobs._remember(ExecutionJobRead(
        attempt_id=preview_id, project_id=project_id, confirmation_id=approval.confirmation_id,
        status="completed", status_url=f"{path}/previews/{preview_id}", created_at="now",
        result=ExecuteResult(total_runs=1, successful=1, failed=0),
    ), scope)
    create = jobs.create

    def create_after_edit(*args, **kwargs):
        if change_plan:
            task_confirmation.prepare_guided_task(store, project_id, _choice(
                store, project_id, positive="control", negative="task",
            ))
        else:
            store.create_snapshot(project_id)
        return create(*args, **kwargs)

    monkeypatch.setattr(jobs, "create", create_after_edit)
    request = {"preview_id": preview_id, "confirmation_id": approval.confirmation_id, "idempotency_key": "formal"}
    try:
        client = TestClient(api_module.app)
        response = client.post(f"{path}/runs?view=receipt", json=request)
        if change_plan:
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "TASK_CONFIRMATION_STALE"
            assert jobs.find_submission(project_id, request["idempotency_key"]) is None
            assert jobs.list(project_id) == [] and submitted == []
        else:
            assert response.status_code == 202
            attempt_id = response.json()["attempt_id"]
            assert submitted == [(project_id, attempt_id)]
            # Replaying the accepted submission still works after another plan change.
            task_confirmation.prepare_guided_task(store, project_id, _choice(
                store, project_id, positive="control", negative="task",
            ))
            replay = client.post(f"{path}/runs?view=receipt", json=request)
            assert replay.status_code == 202 and replay.json()["attempt_id"] == attempt_id
            assert submitted == [(project_id, attempt_id)]
    finally:
        jobs.shutdown()


@pytest.mark.parametrize(("edit_point", "change_plan"), [
    ("scope", True), ("queue", True), ("queue", False),
])
def test_guided_preview_rechecks_original_confirmation_before_queueing(prepared, monkeypatch, edit_point, change_plan):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.routers import guided_task as router

    store, project_id, _ = prepared
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *_args, **_kwargs: ({"task": 1, "control": 1}, 0),
    )
    plan = task_confirmation.prepare_guided_task(store, project_id, _choice(store, project_id))
    approval = task_confirmation.confirm_task(store, project_id, task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Fixture owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    ))
    jobs = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", jobs)
    submitted = []
    monkeypatch.setattr(jobs, "_submit", submitted.append)
    holder, method = (router, "prepare_task_preview") if edit_point == "scope" else (jobs, "create")
    original = getattr(holder, method)

    def compete_before_admission(*args, **kwargs):
        if change_plan:
            task_confirmation.prepare_guided_task(store, project_id, _choice(
                store, project_id, positive="control", negative="task",
            ))
        else:
            store.create_snapshot(project_id)
        return original(*args, **kwargs)

    monkeypatch.setattr(holder, method, compete_before_admission)
    path = f"/api/projects/{project_id}/guided-task"
    request = {"record_id": _RECORD, "confirmation_id": approval.confirmation_id, "idempotency_key": "preview"}
    try:
        client = TestClient(api_module.app)
        response = client.post(f"{path}/previews?view=receipt", json=request)
        if change_plan:
            assert response.status_code == 409
            assert response.json()["detail"]["code"] == "TASK_CONFIRMATION_STALE"
            assert jobs.find_submission(project_id, request["idempotency_key"]) is None
            assert jobs.list(project_id, preview=True) == [] and submitted == []
        else:
            assert response.status_code == 202
            attempt = response.json()["attempt_id"]
            assert submitted == [(project_id, attempt)]
            # Historically accepted keys resolve even after the analysis is changed.
            task_confirmation.prepare_guided_task(store, project_id, _choice(
                store, project_id, positive="control", negative="task",
            ))
            replay = client.post(f"{path}/previews?view=receipt", json=request)
            assert replay.status_code == 202 and replay.json()["attempt_id"] == attempt
            assert submitted == [(project_id, attempt)]
    finally:
        jobs.shutdown()


@pytest.mark.parametrize("kind", ["preview", "formal"])
def test_guided_submission_rejects_replaced_approval_during_validation(prepared, monkeypatch, kind):
    import fnirs_flow.api.app as api_module

    store, project_id, _ = prepared
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *_args, **_kwargs: ({"task": 1, "control": 1}, 0),
    )
    plan = task_confirmation.prepare_guided_task(store, project_id, _choice(store, project_id))
    request = task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="First operator", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    )
    approved = task_confirmation.confirm_task(store, project_id, request)
    jobs = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(api_module, "_job_manager", jobs)
    submitted = []
    monkeypatch.setattr(jobs, "_submit", submitted.append)
    path = f"/api/projects/{project_id}/guided-task"
    if kind == "formal":
        jobs._remember(ExecutionJobRead(
            attempt_id="preview", project_id=project_id, confirmation_id=approved.confirmation_id,
            status="completed", status_url=f"{path}/previews/preview", created_at="now",
            result=ExecuteResult(total_runs=1, successful=1, failed=0),
        ), prepare_task_preview(store, project_id, _RECORD))
    original_get = task_confirmation.get_confirmation
    replacements = []

    def replace_after_read(db, project):
        prior = original_get(db, project)
        monkeypatch.setattr(task_confirmation, "get_confirmation", original_get)
        replacements.append(task_confirmation.confirm_task(
            db, project, request.model_copy(update={"approved_by": "Second operator"}),
        ))
        return prior

    monkeypatch.setattr(task_confirmation, "get_confirmation", replace_after_read)
    body = {"confirmation_id": approved.confirmation_id, "idempotency_key": "stale-approval"}
    action, identity = (
        ("previews", {"record_id": _RECORD}) if kind == "preview" else ("runs", {"preview_id": "preview"})
    )
    try:
        client = TestClient(api_module.app)
        response = client.post(f"{path}/{action}?view=receipt", json={**body, **identity})
        [replacement] = replacements
        assert replacement.plan.plan_id == approved.plan.plan_id
        assert replacement.confirmation_id != approved.confirmation_id
        assert response.status_code == 409 and response.json()["detail"]["code"] == "TASK_CONFIRMATION_STALE"
        next_request = response.json()["detail"]["next_request"]
        assert next_request == {
            "action": "read_task_plan", "method": "GET", "path": f"{path}/plan", "arguments": {"view": "receipt"},
        }
        revision = store.get(project_id).revision
        review = client.get(next_request["path"], params=next_request["arguments"])
        assert review.status_code == 200 and review.json()["plan_id"] == replacement.plan.plan_id
        assert store.get(project_id).revision == revision
        assert jobs.find_submission(project_id, body["idempotency_key"]) is None
        assert submitted == []
    finally:
        jobs.shutdown()


@pytest.mark.parametrize(("scenario", "view"), [("plan", "receipt"), ("approver", "full"), ("twice", "receipt")])
def test_confirmation_read_keeps_status_and_revision_together(prepared, monkeypatch, scenario, view):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.routers import guided_task as router

    store, project_id, _ = prepared
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *_args, **_kwargs: ({"task": 1, "control": 1}, 0),
    )
    plan = task_confirmation.prepare_guided_task(store, project_id, _choice(store, project_id))
    request = task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Fixture owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    )
    old = task_confirmation.confirm_task(store, project_id, request)
    check = router.check_confirmation
    changes = []

    def change_after_check(project_store, selected_project, confirmation_id):
        validated = check(project_store, selected_project, confirmation_id)
        if len(changes) < (2 if scenario == "twice" else 1):
            if scenario == "plan":
                task_confirmation.prepare_guided_task(store, project_id, _choice(
                    store, project_id, positive="control", negative="task",
                ))
                changes.append(old.confirmation_id)
            else:
                updated = task_confirmation.confirm_task(
                    store, project_id, request.model_copy(update={"approved_by": f"Fixture reviewer {len(changes)}"}),
                )
                changes.append(updated.confirmation_id)
        return validated

    monkeypatch.setattr(router, "check_confirmation", change_after_check)
    path = f"/api/projects/{project_id}/guided-task"
    client = TestClient(api_module.app)
    reading = client.get(f"{path}/read/v1/confirmation", params={"view": view})
    value = reading.json()
    if scenario == "twice":
        assert reading.status_code == 409 and len(changes) == 2
        detail = value["detail"]
        assert detail["code"] == "PROJECT_REVISION_CONFLICT"
        assert detail["current_revision"] == store.get(project_id).revision
        assert detail["next_request"] == {
            "action": "read_confirmation", "method": "GET", "path": f"{path}/confirmation",
            "arguments": {"view": view},
        }
        assert "confirmation" not in detail
        reading = client.get(detail["next_request"]["path"], params=detail["next_request"]["arguments"])
        value = reading.json()
    assert reading.status_code == 200 and value["revision"] == store.get(project_id).revision
    assert value["confirmation"]["confirmation_id"] == changes[-1]
    if scenario == "plan":
        assert value["status"] == "stale" and value["next_request"] is None
    else:
        assert value["status"] == "current"
        assert value["next_request"]["body"]["confirmation_id"] == changes[-1]


@pytest.mark.parametrize(("scenario", "view"), [("plan", "receipt"), ("approver", "full")])
def test_confirmation_write_receipt_keeps_committed_revision(prepared, monkeypatch, scenario, view):
    import fnirs_flow.api.app as api_module
    from fnirs_flow.api.routers import guided_task as router

    store, project_id, _ = prepared
    monkeypatch.setattr(api_module, "_store", store)
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *_args, **_kwargs: ({"task": 1, "control": 1}, 0),
    )
    plan = task_confirmation.prepare_guided_task(store, project_id, _choice(store, project_id))
    request = task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="Fixture owner", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    )
    confirm = task_confirmation.confirm_task_with_revision

    def change_after_commit(project_store, selected_project, approval):
        saved, revision = confirm(project_store, selected_project, approval)
        assert store.get(project_id).revision == revision
        if scenario == "plan":
            task_confirmation.prepare_guided_task(store, project_id, _choice(
                store, project_id, positive="control", negative="task",
            ))
        else:
            confirm(store, project_id, request.model_copy(update={"approved_by": "Second reviewer"}))
        return saved, revision

    monkeypatch.setattr(router, "confirm_task_with_revision", change_after_commit)
    path = f"/api/projects/{project_id}/guided-task/confirmation"
    client = TestClient(api_module.app)
    response = client.post(path, params={"view": view}, json=request.model_dump())
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["revision"] == plan.revision + 1
    assert receipt["confirmation"]["approved_by"] == request.approved_by
    assert receipt["next_action"] == "read_confirmation"
    assert receipt["next_request"] == {
        "action": "read_confirmation", "method": "GET", "path": path, "arguments": {"view": view},
    }
    current = client.get(path, params=receipt["next_request"]["arguments"]).json()
    assert current["revision"] == receipt["revision"] + 1
    if scenario == "plan":
        assert current["status"] == "stale" and current["next_request"] is None
    else:
        assert current["status"] == "current" and current["confirmation"]["approved_by"] == "Second reviewer"
        assert current["confirmation"]["confirmation_id"] != receipt["confirmation"]["confirmation_id"]


def test_confirmation_preserves_revision_only_changes_and_rejects_changed_events(prepared, monkeypatch):
    store, project_id, events = prepared
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    _prepare(store, project_id)
    plan = task_confirmation.read_task_plan(store, project_id)
    request = task_confirmation.TaskApprovalRequest(
        plan_id=plan.plan_id, approved_by="fixture operator", preview_record_id=_RECORD, formal_record_ids=[_RECORD],
    )
    confirmation = task_confirmation.confirm_task(store, project_id, request)
    store.create_snapshot(project_id)
    _, current, _ = task_confirmation.check_confirmation(store, project_id, confirmation.confirmation_id)
    assert current.revision > plan.revision
    assert current.plan_id == plan.plan_id
    replayed, revision = task_confirmation.confirm_task_with_revision(store, project_id, request)
    assert replayed == confirmation and revision == current.revision == store.get(project_id).revision

    events.write_text("onset\tduration\ttrial_type\n0\t1\ttask\n2\t1\tcontrol\n", encoding="utf-8")
    with pytest.raises(task_confirmation.TaskConfirmationError, match="inputs changed"):
        task_confirmation.check_confirmation(store, project_id, confirmation.confirmation_id)


def test_confirmation_rejects_a_changed_formal_recording_to_events_mapping(prepared, monkeypatch):
    store, project_id, events = prepared
    root = events.parents[2]
    nirs = root / "sub-02" / "nirs"
    nirs.mkdir(parents=True)
    (nirs / "sub-02_task-test_nirs.snirf").write_bytes(b"second recording")
    original_events = nirs / "sub-02_task-test_events.tsv"
    original_events.write_bytes(events.read_bytes())
    alternate_events = nirs / "alternate.tsv"
    alternate_events.write_bytes(events.read_bytes())
    discover_project_data(store, project_id, "project-local-data")
    monkeypatch.setattr(
        task_confirmation, "inspect_mne_task_inputs", lambda *args, **kwargs: ({"task": 1, "control": 1}, 0),
    )
    _prepare(store, project_id)
    plan = task_confirmation.read_task_plan(store, project_id)
    confirmation = task_confirmation.confirm_task(
        store, project_id, task_confirmation.TaskApprovalRequest(
            plan_id=plan.plan_id, approved_by="fixture operator", preview_record_id=_RECORD,
            formal_record_ids=plan.formal_record_ids,
        ),
    )
    manifest_path = store.get_output_dir(project_id) / "compiled" / "data_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    second = next(row for row in manifest["subject_session_runs"] if row["subject"] == "02")
    alternative = alternate_events.relative_to(root).as_posix()
    second.update(events_path=alternative, events_uri=f"external-data://project-local-data/{alternative}")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    changed = task_confirmation.read_task_plan(store, project_id)
    assert changed.input_files == plan.input_files
    assert changed.records["sub-02_task-test"]["event_counts"] == plan.records["sub-02_task-test"]["event_counts"]
    with pytest.raises(task_confirmation.TaskConfirmationError, match="model, inputs, or scope changed"):
        task_confirmation.check_confirmation(store, project_id, confirmation.confirmation_id)


def test_guided_selection_validates_data_and_preserves_the_same_flow(prepared):
    store, project_id, _ = prepared
    assert _choice(store, project_id, omission_reason=None).omission_reason == ""
    with pytest.raises(ValueError, match="no confirmed short"):
        guided_task.configure_guided_task(store, project_id, _choice(store, project_id, short_channel="apply"))
    with pytest.raises(ValueError, match="different conditions"):
        guided_task.configure_guided_task(store, project_id, _choice(store, project_id, negative="task"))
    with pytest.raises(ValueError, match="Record why"):
        guided_task.configure_guided_task(store, project_id, _choice(store, project_id, omission_reason=" "))

    choice = _choice(store, project_id)
    guided_task.configure_guided_task(store, project_id, choice)
    with pytest.raises(ProjectRevisionConflictError):
        guided_task.configure_guided_task(store, project_id, choice)
    flow = guided_task._read_flow(store, project_id)
    contrast = flow.get_atom("estimate_contrast")
    assert contrast is not None
    assert contrast.config["contrasts"][0]["weights"] == [1, -1]
    assert flow.get_atom("guided_short_channel") is None
    assert guided_task.get_guided_task(store, project_id).selection == choice


def test_preview_rejects_group_dependency():
    dag = {
        "atoms": [
            {"atom_id": "qc_metrics", "operation": "compute_qc", "execution_scope": "run"},
            {"atom_id": "channel_output", "operation": "channel_output", "execution_scope": "run"},
            {"atom_id": "group", "operation": "group_summary", "execution_scope": "group"},
        ],
        "edges": [{"source": "group", "target": "channel_output"}],
        "execution_layers": [["group", "qc_metrics"], ["channel_output"]],
    }
    with pytest.raises(ValueError, match="non-recording dependency"):
        first_level_dag(dag)


@pytest.mark.parametrize("change", ["events", "flow", "rebind"])
def test_queued_preview_rejects_mutations_and_keeps_formal_state(prepared, monkeypatch, change):
    store, project_id, events = prepared
    scope = _prepare(store, project_id)
    manager = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(manager, "_submit", lambda _key: None)
    job = manager.create(project_id, preview_scope=scope)
    try:
        if change == "events":
            events.write_bytes(events.read_bytes() + b"2\t1\ttask\n")
        elif change == "flow":
            flow = guided_task._read_flow(store, project_id)
            flow.description = "Changed after queue"
            store.update_flow(project_id, flow.model_dump(mode="json", by_alias=True, exclude_none=True))
        else:
            root = events.parents[2].parent / "new-dataset"
            moved = root / "sub-01" / "nirs"
            moved.mkdir(parents=True)
            for source in events.parent.iterdir():
                (moved / source.name).write_bytes(source.read_bytes())
            store.bind_dataset("project-local-data", root, project_id=project_id)
        before = get_project_status(store, project_id)
        manager._run((project_id, job.attempt_id))
        terminal = manager.get(project_id, job.attempt_id, preview=True)
        assert terminal is not None and terminal.status == "failed" and terminal.error
        assert terminal.result is None
        assert manager.get(project_id, job.attempt_id) is None
        assert manager.list(project_id) == []
        assert not manager.preview_output_dir(project_id, job.attempt_id).exists()
        assert get_project_status(store, project_id) == before
    finally:
        manager.shutdown()


def test_preview_queue_has_separate_cancellation_and_restart(prepared, monkeypatch):
    store, project_id, _ = prepared
    scope = _prepare(store, project_id)
    manager = ExecutionJobManager(store, recover=False)
    monkeypatch.setattr(manager, "_submit", lambda _key: None)
    cancelled = manager.create(project_id, preview_scope=scope)
    waiting = manager.create(project_id, preview_scope=scope)
    assert manager.cancel(project_id, cancelled.attempt_id) is None
    assert manager.cancel(project_id, cancelled.attempt_id, preview=True) is not None
    manager._run((project_id, cancelled.attempt_id))
    manager.shutdown()

    recovered = ExecutionJobManager(ProjectStore(store._base_dir))
    try:
        terminal = recovered.get(project_id, cancelled.attempt_id, preview=True)
        assert terminal is not None and terminal.status == "cancelled"
        interrupted = recovered.get(project_id, waiting.attempt_id, preview=True)
        assert interrupted is not None and interrupted.status == "failed"
        assert interrupted.error and "interrupted" in interrupted.error
        assert recovered.list(project_id) == []
        assert recovered.get("another-project", waiting.attempt_id, preview=True) is None
        assert not Path(recovered.preview_output_dir(project_id, waiting.attempt_id)).exists()
    finally:
        recovered.shutdown()


def test_running_preview_can_be_cancelled(prepared, monkeypatch):
    store, project_id, _ = prepared
    scope = _prepare(store, project_id)
    started = Event()
    release = Event()

    def run(*args):
        cancel_check = args[-1]
        started.set()
        assert release.wait(5)
        assert cancel_check()
        raise ExecutionCancelledError("Preview cancelled")

    monkeypatch.setattr("fnirs_flow.api.jobs.execute_task_preview", run)
    manager = ExecutionJobManager(store, recover=False)
    try:
        job = manager.create(project_id, preview_scope=scope)
        assert started.wait(5)
        current = manager.cancel(project_id, job.attempt_id, preview=True)
        assert current is not None and current.status == "cancelling"
        release.set()
    finally:
        release.set()
        manager.shutdown()
    cancelled = manager.get(project_id, job.attempt_id, preview=True)
    assert cancelled is not None and cancelled.status == "cancelled" and cancelled.result is None
    assert manager.list(project_id) == []


def test_second_manager_does_not_mark_a_live_preview_interrupted(prepared, monkeypatch):
    store, project_id, _ = prepared
    scope = _prepare(store, project_id)
    started = Event()
    release = Event()
    calls = []

    def run(*args):
        calls.append(args[3])
        started.set()
        assert release.wait(5)
        assert args[-1]()
        raise ExecutionCancelledError("cancelled")

    monkeypatch.setattr("fnirs_flow.api.jobs.execute_task_preview", run)
    first = ExecutionJobManager(store, recover=False)
    second = None
    try:
        preview = first.create(project_id, preview_scope=scope, idempotency_key="live-preview")
        assert started.wait(5)
        second = ExecutionJobManager(ProjectStore(store._base_dir))
        assert second.get(project_id, preview.attempt_id, preview=True).status == "running"
        assert second.find_submission(project_id, "live-preview").attempt_id == preview.attempt_id
        assert second.cancel(project_id, preview.attempt_id, preview=True).cancel_requested
    finally:
        release.set()
        first.shutdown()
        if second is not None:
            second.shutdown()
    assert second.get(project_id, preview.attempt_id, preview=True).status == "cancelled"
    assert calls == [preview.attempt_id]
