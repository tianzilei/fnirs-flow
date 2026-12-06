"""Check versioned project writes, discovery fallback and interrupted receipts."""

import json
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
    server, = guided_action_catalog(app.openapi(), only=action)
    assert guided_write_contract(client) == guided_write_contract(server)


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
