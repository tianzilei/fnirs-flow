"""Guided CLI must not resubmit incomplete writes or trust a receipt for the wrong scope."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fnirs_flow import cli_task as task
from fnirs_flow.cli import main


@pytest.mark.parametrize(
    "options,expected",
    [
        (["create_project", "--wait"], "--wait"),
        (["create_project", "--only", "read_task_state"], "--only"),
        (["create_project", "--audience", "host"], "--audience"),
        (["actions", "--only", "confirm_task", "--audience", "host", "--from", "file"], "host catalog"),
        (["read_task_state", "--creation-key", "a" * 20], "--creation-key"),
        (["create_project", "--creation-key", "short"], "16 to 128"),
        (["recover_project_creation"], "--creation-key"),
        (["actions", "--audience", "host"], "FNIRS_GUIDED_OPERATOR_TOKEN"),
    ],
)
def test_incompatible_options_make_no_requests(options, expected, capsys, monkeypatch):
    monkeypatch.delenv("FNIRS_GUIDED_OPERATOR_TOKEN", raising=False)
    monkeypatch.setattr(task._TaskClient, "request", lambda *a, **kw: pytest.fail("unexpected request"))
    assert main(["task", *options]) == 1
    assert expected in capsys.readouterr().err


def test_receipt_lookup_fails_closed(monkeypatch):
    for reply, exc in [
        (None, TimeoutError),
        ({"id": "!"}, ValueError),
        ({"id": "project", "integrity_status": "pending"}, ValueError),
    ]:
        monkeypatch.setattr(task, "_read_with_retries", Mock(return_value=reply))
        with pytest.raises(exc):
            task._read_creation_receipt(None, "x" * 16)


def test_invalid_approval_or_timed_out_plan_never_submits(monkeypatch, tmp_path):
    path = tmp_path / "approval.json"
    args = SimpleNamespace(approval=path, project_id="trial", api_url="http://localhost", timeout=1)
    lookup = Mock(return_value=None)
    monkeypatch.setattr(task, "_read_with_retries", lookup)
    for records, exc in [(["a", "a"], ValueError), (["a", "b"], TimeoutError)]:
        path.write_text(
            json.dumps(
                dict(
                    project_id="trial",
                    approved_by="reviewer",
                    plan_id="1" * 64,
                    execution_plan_sha256="2" * 64,
                    preview_record_id="a",
                    formal_record_ids=records,
                )
            )
        )
        with pytest.raises(exc):
            task._confirm_from_approval(args)
    assert lookup.call_count == 1


def test_wait_does_not_rewrite_or_invent_status_path(monkeypatch):
    body = dict(record_id="r", confirmation_id="confirmed", idempotency_key="key")
    identity = task._submission_identity("start_preview", "trial", body)
    with pytest.raises(ValueError, match="attempt ID"):
        task._wait_for_submitted_attempt(None, "start_preview", "trial", body, identity, view=None, server_wait=1)
    route = "/api/projects/trial/guided-task/previews/id"
    attempt = dict(identity, attempt_id="id", status_url=route, status="queued")
    lookup = Mock(return_value={**attempt, "status": "completed"})
    monkeypatch.setattr(task, "_wait_for_attempt", lookup)
    assert (
        task._wait_for_submitted_attempt(None, "start_preview", "trial", body, attempt, view=None, server_wait=1)[
            "status"
        ]
        == "completed"
    )
    assert lookup.call_args.args[1] == route


def test_interrupted_write_without_valid_revision_or_plan(monkeypatch):
    client = SimpleNamespace(timeout=1)
    monkeypatch.setattr(task, "_post_for_recovery", Mock(side_effect=task._WriteOutcomeUnknown("lost")))
    with pytest.raises(ValueError, match="interrupted"):
        task._start_with_recovery(client, "trial", "/", dict(mode="own", revision=True))
    with pytest.raises(ValueError, match="interrupted"):
        task._setup_write_with_recovery(client, "prepare_task", "trial", "/", dict(revision=-1))
    body = dict(revision=2, record_id="r")
    receipt = dict(
        status="prepared",
        project_id="trial",
        revision=3,
        request_sha256=task.guided_write_sha256("trial", "prepare_task", body),
        plan={"revision": 4},
    )
    monkeypatch.setattr(task, "_read_with_retries", Mock(return_value=receipt))
    with pytest.raises(ValueError, match="plan does not match"):
        task._setup_write_with_recovery(client, "prepare_task", "trial", "/", body)


def test_preflight_cannot_verify_missing_recordings(monkeypatch):
    state = dict(
        active=True,
        revision=2,
        guided_write_sha256="hash",
        records=[None],
        next_request=dict(action="read_task_state", method="GET", path="/api/projects/trial/guided-task"),
    )
    reply = dict(project_id="trial", state=state)
    monkeypatch.setattr(task, "_read_with_retries", Mock(return_value=reply))
    monkeypatch.setattr(task, "_read_versioned_action", Mock(return_value=reply))
    assert task._read_bound_preflight_recovery(None, "trial", 1, "hash", 9)["preflight_status"] == "binding_unverified"
    assert (
        task._read_full_preflight_v1(None, SimpleNamespace(project_id="trial"), {})["preflight_status"] == "unverified"
    )


def test_dangling_json_filename_and_ambiguous_catalog(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "{}").symlink_to(tmp_path / "missing")
    with pytest.raises(FileNotFoundError):
        task._action_inputs("{}")
    path = tmp_path / "catalog.json"
    action = dict(tool=dict(function=dict(name="read", description="x" * 8500, parameters={"properties": {}})))
    path.write_text(json.dumps({"enabled": True, "actions": [action, action]}))
    with pytest.raises(ValueError, match="distinct"):
        task._load_saved_catalog(path)
    assert task._list_actions({"enabled": True, "actions": [action]}, None, None) == 0
    assert "description" not in json.loads(capsys.readouterr().out)["actions"][0]["tool"]["function"]


@pytest.mark.parametrize(
    "argv,route,reason",
    [
        (["actions-disabled"], None, "disabled"),
        (["create_project", "--creation-key", "x" * 20], None, "creation keys"),
        (["create_project"], ("GET", "/api/projects", None), "creation route"),
        (["create_project"], ("POST", "/api/projects", {}), "project name"),
        (["bind_task_data", "--preflight"], ("GET", "/api/projects", None), "binding action"),
        (["read_task_state", "--preflight"], ("GET", "/api/projects", None), "state route"),
        (["start_preview", "--wait"], ("POST", "/api/projects", {}), "Waiting on submission"),
    ],
)
def test_catalog_cannot_authorize_inconsistent_actions(monkeypatch, capsys, argv, route, reason):
    monkeypatch.setenv("FNIRS_GUIDED_OPERATOR_TOKEN", "fixture")
    monkeypatch.setenv("FNIRS_TASK_WRITE_V1", "1")
    monkeypatch.setattr(
        task,
        "_read_with_retries",
        Mock(
            return_value={
                "enabled": argv[0] != "actions-disabled",
                "creation_receipt": task._CREATION_RECEIPT_PATH if route else "",
            }
        ),
    )
    monkeypatch.setattr(task, "_read_v1", Mock(return_value=None))
    monkeypatch.setattr(task, "_request_for_action", Mock(return_value=route))
    monkeypatch.setattr(task._TaskClient, "request", lambda *a, **kw: pytest.fail("unexpected write"))
    assert main(["task", *argv]) == 1
    assert reason in capsys.readouterr().err


def test_checked_write_accepts_already_parsed_fields(monkeypatch, capsys):
    from fnirs_flow.cli_parser import build_parser

    monkeypatch.setenv("FNIRS_TASK_WRITE_V1", "1")
    monkeypatch.setenv("FNIRS_GUIDED_OPERATOR_TOKEN", "fixture")
    action = "start_guided_task"
    args = build_parser().parse_args(["task", action, "--project-id", "p"])
    supplied = {"mode": "own", "revision": 1}
    method = Mock(return_value={"active": True})
    monkeypatch.setattr(task, "_start_with_recovery", method)
    assert task._run_guided_action(args, supplied_values=supplied) == 0
    assert method.call_args.args[-1] == supplied and json.loads(capsys.readouterr().out)["active"]
