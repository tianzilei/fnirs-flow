"""Check versioned project writes, discovery fallback and interrupted receipts."""

import json
from copy import deepcopy
from email.message import Message
from io import BytesIO, StringIO
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from fnirs_flow import cli_task
from fnirs_flow.api.app import app
from fnirs_flow.api.guided_actions import (
    GUIDED_WRITE_CONTRACT_HEADER,
    guided_action_catalog,
    guided_write_contract,
    guided_write_v1,
)
from fnirs_flow.application.project_use_cases import ProjectStore
from fnirs_flow.cli import main


@pytest.mark.parametrize("action", [
    "start_guided_task", "bind_task_data", "prepare_task", "confirm_task", "start_preview", "start_formal",
])
def test_client_write_contract_matches_live_action(action):
    _, client = guided_write_v1(action)
    server, = guided_action_catalog(app.openapi(), only=action, include_host=True)
    assert guided_write_contract(client) == guided_write_contract(server)


def test_write_contract_changes_with_field_constraints_and_header_requirements():
    _, original = guided_write_v1("confirm_task")
    revised = deepcopy(original)
    revised["tool"]["function"]["parameters"]["properties"]["plan_id"]["minLength"] = 2
    assert guided_write_contract(revised) != guided_write_contract(original)
    revised = deepcopy(original)
    assert "headers" not in revised["http"]
    revised["http"]["headers"] = {"X-FNIRS-Operator-Token": {"required": True}}
    assert guided_write_contract(revised) != guided_write_contract(original)


def test_wrong_contract_does_not_start_guided_task(tmp_path, monkeypatch):
    import fnirs_flow.api.app as api_module

    store = ProjectStore(tmp_path)
    project = store.create("Checked workspace")
    monkeypatch.setattr(api_module, "_store", store)
    url = f"/api/projects/{project.id}/guided-task/write/v1/start"
    arguments = {"mode": "own", "revision": project.revision}
    _, entry = guided_write_v1("start_guided_task")
    digest = guided_write_contract(entry)
    with TestClient(app) as client:
        for untrusted in ({}, {GUIDED_WRITE_CONTRACT_HEADER: "0" * 64}):
            result = client.post(url, headers=untrusted, json=arguments)
            assert result.status_code == 412
            assert store.get(project.id).revision == project.revision
        accepted = client.post(url, headers={GUIDED_WRITE_CONTRACT_HEADER: digest}, json=arguments)
        assert accepted.status_code == 200 and accepted.headers[GUIDED_WRITE_CONTRACT_HEADER] == digest
        assert store.get(project.id).revision == project.revision + 1


def test_checked_route_leaves_post_for_follow_up_export_on_its_own_route():
    client = cli_task._TaskClient("http://127.0.0.1:8000", 5)
    project = "/api/projects/project-a"
    alias = f"{project}/guided-task/write/v1/formal"
    ordinary = f"{project}/guided-task/runs"
    export = f"{project}/export-package"
    client.checked_write = ordinary, alias, "digest"
    calls = []

    class Response(BytesIO):
        headers = {GUIDED_WRITE_CONTRACT_HEADER: "digest"}

    class Opener:
        def open(self, request, timeout):
            calls.append((
                urlsplit(request.full_url).path, request.get_header(GUIDED_WRITE_CONTRACT_HEADER.capitalize()),
            ))
            return Response(b"{}")

    client.opener = Opener()
    client.request("POST", f"{ordinary}?view=receipt", {"preview_id": "preview-a"})
    client.request("POST", export, {"run_id": "batch-a"})
    assert calls == [(alias, "digest"), (export, None)]


@pytest.mark.parametrize("scenario,expected", [
    ("normal", 0), ("legacy", 0), ("contract_mismatch", 0), ("business_rejection", 1),
    ("api_denied", 1), ("confirmed_route_missing_project", 1), ("ambiguous_response", 0), ("gateway_loss", 0),
    ("invalid_receipt", 0),
])
def test_checked_start_falls_back_only_before_execution(monkeypatch, capsys, scenario, expected):
    monkeypatch.setenv("FNIRS_TASK_WRITE_V1", "1")
    monkeypatch.setattr("sys.stdin", StringIO('{"mode":"own","revision":4}'))
    base = "/api/projects/project-a/guided-task"
    alias = f"{base}/write/v1/start"
    _, entry = guided_write_v1("start_guided_task")
    digest = guided_write_contract(entry)
    saved = {
        "active": True, "mode": "own", "revision": 5,
        "next_request": {"action": "bind_task_data", "method": "POST", "path": base + "/bind",
                         "body": {"revision": 5}},
    }
    calls = []

    class Response(BytesIO):
        def __init__(self, payload, *, verified=False):
            super().__init__(json.dumps(payload).encode())
            self.headers = Message()
            if verified:
                self.headers[GUIDED_WRITE_CONTRACT_HEADER] = digest

    class Opener:
        def open(self, request, timeout):
            path = urlsplit(request.full_url).path
            calls.append((request.get_method(), path))
            if request.get_method() == "POST":
                assert json.loads(request.data) == {"mode": "own", "revision": 4}
            if path == alias:
                assert request.get_header(GUIDED_WRITE_CONTRACT_HEADER.capitalize()) == digest
                if scenario == "normal":
                    return Response(saved, verified=True)
                if scenario == "ambiguous_response":
                    return Response(saved)
                if scenario == "invalid_receipt":
                    return Response([], verified=True)
                status, body, headers = {
                    "legacy": (405, "Method Not Allowed", {"Allow": "GET"}),
                    "contract_mismatch": (412, {"code": "GUIDED_WRITE_CONTRACT_MISMATCH"}, {}),
                    "business_rejection": (409, {"code": "PROJECT_REVISION_CONFLICT"}, {}),
                    "api_denied": (401, "Missing key", {}),
                    "confirmed_route_missing_project": (404, "Project not found.", {}),
                    "gateway_loss": (504, "Timed out", {}),
                }[scenario]
                raise HTTPError(request.full_url, status, str(status), headers,
                                BytesIO(json.dumps({"detail": body}).encode()))
            if path == "/api/guided-task/actions":
                return Response({"enabled": True, "actions": guided_action_catalog(app.openapi())})
            assert path == base
            return Response(saved)

    monkeypatch.setattr(cli_task, "build_opener", lambda *_: Opener())
    status = main(["task", "start_guided_task", "--project-id", "project-a", "--input", "-"])
    assert status == expected
    expected_calls = [("POST", alias)]
    if scenario in {"legacy", "contract_mismatch"}:
        expected_calls += [("GET", "/api/guided-task/actions"), ("POST", base)]
    recovered = scenario in {"ambiguous_response", "gateway_loss", "invalid_receipt"}
    if recovered:
        expected_calls.append(("GET", base))
    assert calls == expected_calls
    if status == 0:
        result = json.loads(capsys.readouterr().out)
        assert result["revision"] == 5
        assert result.get("startup_state_recovered", False) == recovered


@pytest.mark.parametrize("change", [
    "none", "missing_file", "missing_approver", "project", "plan", "parameters", "preview", "formal",
    "model_input", "confirmation_receipt", "reordered",
])
def test_host_approval_is_bound_to_the_current_task(monkeypatch, tmp_path, capsys, change):
    monkeypatch.delenv("FNIRS_GUIDED_OPERATOR_TOKEN", raising=False)
    approval = {
        "project_id": "project-a", "approved_by": "Researcher",
        "plan_id": "a" * 64, "execution_plan_sha256": "b" * 64,
        "preview_record_id": "preview-a", "formal_record_ids": ["preview-a", "record-b"],
    }
    scope = {key: value for key, value in approval.items() if key not in {"project_id", "approved_by"}}
    plan = dict(scope)
    saved_plan = dict(scope)
    body = {key: value for key, value in approval.items() if key not in {"project_id", "execution_plan_sha256"}}
    calls = []
    base = "/api/projects/project-a/guided-task"
    file = tmp_path / "trusted-approval.json"
    if change == "missing_approver":
        del approval["approved_by"]
    if change == "project":
        approval["project_id"] = "project-b"
    if change == "plan":
        plan["plan_id"] = "c" * 64
    if change == "parameters":
        plan["execution_plan_sha256"] = "c" * 64
    if change == "preview":
        plan["preview_record_id"] = "preview-b"
    if change == "formal":
        plan["formal_record_ids"] = ["preview-a"]
    if change == "confirmation_receipt":
        saved_plan["formal_record_ids"] = ["preview-a"]
    if change == "reordered":
        plan["formal_record_ids"] = saved_plan["formal_record_ids"] = ["record-b", "preview-a"]
    if change != "missing_file":
        file.write_text(json.dumps(approval), encoding="utf-8")

    class Opener:
        def open(self, request, timeout):
            path = urlsplit(request.full_url).path
            calls.append((request.method, path))
            if request.method == "GET":
                assert path == f"{base}/plan"
                return BytesIO(json.dumps(plan).encode())
            assert request.method == "POST" and path == f"{base}/confirmation"
            assert request.get_header("X-fnirs-operator-token") is None
            assert json.loads(request.data) == body
            return BytesIO(json.dumps({
                "confirmation": {
                    "confirmation_id": "confirmed", "project_id": "project-a",
                    "approved_by": "Researcher", "plan": saved_plan,
                },
            }).encode())

    monkeypatch.setattr(cli_task, "build_opener", lambda *_handlers: Opener())
    cli = ["task", "confirm_task", "--project-id", "project-a", "--approval", str(file)]
    if change == "model_input":
        cli.extend(["--input", json.dumps({"approved_by": "Model"})])
    result = main(cli)
    output = capsys.readouterr()

    if change in {"none", "confirmation_receipt", "reordered"}:
        assert calls == [("GET", f"{base}/plan"), ("POST", f"{base}/confirmation")]
    elif change in {"plan", "parameters", "preview", "formal"}:
        assert calls == [("GET", f"{base}/plan")]
        assert "Obtain a new approval" in output.err
    else:
        assert calls == []
    if change in {"none", "reordered"}:
        assert result == 0
        assert json.loads(output.out)["confirmation"]["approved_by"] == "Researcher"
    else:
        assert result == 1
        assert not output.out


@pytest.mark.parametrize("action,arguments,suffix", [
    ("confirm_task", {"approved_by": "Model", "plan_id": "plan", "preview_record_id": "r",
                      "formal_record_ids": ["r"]}, "/confirmation"),
    ("archive_formal", {"archived_by": "Model", "attempt_id": "run"}, "/attempts/run/archive"),
])
def test_cli_accepts_signed_actions_without_operator_token(monkeypatch, capsys, action, arguments, suffix):
    monkeypatch.delenv("FNIRS_GUIDED_OPERATOR_TOKEN", raising=False)
    calls = []

    def request(self, method, path, data=None, **kwargs):
        assert "X-FNIRS-Operator-Token" not in self.headers
        if method == "GET":
            assert path == f"/api/guided-task/actions?only={action}"
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
        calls.append((method, path.partition("?")[0], data))
        return {"signed": True}

    monkeypatch.setattr(cli_task._TaskClient, "request", request)
    cli = ["task", action, "--project-id", "project-a", "--input"]
    assert main([*cli, "{}"]) == 1
    assert calls == []
    assert main([*cli, json.dumps(arguments)]) == 0
    assert calls == [("POST", f"/api/projects/project-a/guided-task{suffix}",
                      {k: v for k, v in arguments.items() if k != "attempt_id"})]


def test_model_catalog_lookup_keeps_project_creation_out_of_saved_catalogs(tmp_path, capsys):
    catalog = tmp_path / "previous-actions.json"
    catalog.write_text(json.dumps({
        "enabled": True, "actions": guided_action_catalog(app.openapi(), include_host=True),
    }))
    assert main(["task", "actions", "--only", "create_project", "--from", str(catalog)]) == 1
    assert "Unknown guided action" in capsys.readouterr().err
