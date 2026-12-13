"""Tests for CLI commands."""

from __future__ import annotations

import json
import zipfile
from copy import deepcopy
from hashlib import sha256
from http.client import IncompleteRead, RemoteDisconnected
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import pytest

from cli import main
from fnirs_flow.execution.models import ExecutionResult, RunExecutionResult


class _TruncatedBody(BytesIO):
    def read(self, size=-1):
        raise IncompleteRead(b'{"detail":', 32)


@pytest.fixture(autouse=True)
def operator_environment(monkeypatch):
    monkeypatch.setenv("FNIRS_GUIDED_OPERATOR_TOKEN", "fixture-local-operator-token")


class TestCLI:
    def test_export_needs_no_profile_and_legacy_names_write_full_packages(self, tmp_path, capsys):
        with pytest.raises(SystemExit) as help_exit:
            main(["export", "--help"])
        assert help_exit.value.code == 0
        assert "--profile" not in capsys.readouterr().out
        compiled = tmp_path / "compiled"
        compiled.mkdir()
        for name in ("plan.json", "execution_dag.json", "risk_register.json", "adapter_manifest.json",
                     "reproducibility_manifest.json"):
            (compiled / name).write_text("{}", encoding="utf-8")
        results = tmp_path / "derivatives"
        results.mkdir()
        (results / "values.csv").write_text("estimate\n0.5\n", encoding="utf-8")
        for name in ("", "submission_package", "reviewer_package", "reproducibility_package"):
            target = tmp_path / (name or "default")
            args = ["export", str(compiled), "--outdir", str(target)]
            assert main(args + (["--profile", name] if name else [])) == 0
            [package] = target.glob("*.fnirsflow.zip")
            with zipfile.ZipFile(package) as archive:
                assert json.loads(archive.read("manifest.json"))["profile"] == "reproducibility_package"
                assert archive.read("derivatives/values.csv") == b"estimate\n0.5\n"

    def test_no_command_returns_0(self):
        result = main([])
        assert result == 0

    @pytest.mark.parametrize(("configured", "explicit", "expected"), [
        (None, None, "http://127.0.0.1:8000"),
        ("", None, "http://127.0.0.1:8000"),
        ("http://127.0.0.1:8940/", None, "http://127.0.0.1:8940"),
        ("https://example.invalid", "http://localhost:8941", "http://localhost:8941"),
        ("https://192.0.2.10", None, None),
    ])
    def test_task_session_origin_obeys_overrides_and_loopback_scope(
        self, monkeypatch, capsys, configured, explicit, expected,
    ):
        from fnirs_flow.cli_task import _TaskClient

        monkeypatch.delenv("FNIRS_TASK_API_URL", raising=False)
        if configured is not None:
            monkeypatch.setenv("FNIRS_TASK_API_URL", configured)
        requests = []

        def request(self, method, path, *, timeout=None):
            requests.append((self.origin, method, path))
            return {"enabled": True, "actions": []}

        monkeypatch.setattr(_TaskClient, "request", request)
        args = ["task", "actions"]
        if explicit is not None:
            args.extend(["--api-url", explicit])
        if expected is None:
            assert main(args) == 1
            assert "--api-url must point to a loopback address" in capsys.readouterr().err
            assert requests == []
        else:
            assert main(args) == 0
            assert requests == [(expected, "GET", "/api/guided-task/actions")]
            assert json.loads(capsys.readouterr().out) == {"enabled": True, "actions": []}

    @pytest.mark.parametrize("form", ["inline", "file", "stdin", "json_named_file", "long_inline", "options"])
    def test_task_create_reads_each_supported_input_form(self, monkeypatch, tmp_path, capsys, form):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        monkeypatch.chdir(tmp_path)
        expected = {"name": "Fixture", "data_root": str(tmp_path / "data"), "description": "\u516c\u5f00\u5939\u5177"}
        if form == "long_inline":
            expected["description"] *= 110
        payload = json.dumps(expected, ensure_ascii=False)
        if form in {"file", "json_named_file"}:
            source = "input.json" if form == "file" else "{}"
            Path(source).write_text(payload, encoding="utf-8")
        elif form == "stdin":
            monkeypatch.setattr("sys.stdin", StringIO(payload))
            source = "-"
        else:
            source = "  " + payload
        writes = []

        def request(self, method, path, body=None, *, timeout=None):
            if method == "GET":
                assert path == "/api/guided-task/actions?only=create_project&audience=host"
                host_actions = guided_action_catalog(app.openapi(), only="create_project", include_host=True)
                return {"enabled": True, "actions": host_actions}
            writes.append((path, body))
            return {"id": "fixture"}

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = ["task", "create_project", "--input", source]
        if form == "options":
            arguments = ["task", "create_project", "--name", expected["name"], "--data-root", expected["data_root"],
                         "--input", json.dumps({"name": expected["name"], "description": expected["description"]})]
        assert main(arguments) == 0
        assert writes == [("/api/guided-task/projects", expected)]
        assert json.loads(capsys.readouterr().out) == {"id": "fixture"}

    @pytest.mark.parametrize(("arguments", "diagnostic"), [
        (["create_project", "--name", "new", "--input", '{"name":"different"}'], "Conflicting values for 'name'"),
        (
            ["create_project", "--data-root", "/new", "--input", '{"data_root":"/other"}'],
            "Conflicting values for 'data_root'",
        ),
        (["export_formal", "--run-id", "one", "--input", '{"run_id":"two"}'], "Conflicting values for 'run_id'"),
        (["bind_task_data", "--data-root", "/new"], "--name and --data-root are supported for create_project."),
        (["read_formal", "--run_id", "one"], "--run-id is supported for export_formal and read_export."),
    ])
    def test_task_options_reject_conflicts_and_wrong_actions_before_http(
        self, monkeypatch, capsys, arguments, diagnostic,
    ):
        from fnirs_flow.cli_task import _TaskClient

        def reject_request(*args, **kwargs):
            raise AssertionError("Invalid action options must not contact the service.")

        monkeypatch.setattr(_TaskClient, "request", reject_request)
        assert main(["task", *arguments]) == 1
        assert diagnostic in capsys.readouterr().err

    @pytest.mark.parametrize(("source", "message"), [
        ('{"name":', "Expecting value"),
        ("[1, 2]", "Action input must be a JSON object"),
        ("absent.json", "No such file or directory"),
    ])
    def test_bad_task_inputs_cannot_trigger_a_write(self, monkeypatch, tmp_path, capsys, source, message):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        monkeypatch.chdir(tmp_path)

        def request(self, method, path, *, timeout=None):
            assert method == "GET" and path == "/api/guided-task/actions?only=create_project&audience=host"
            return {"enabled": True, "actions": guided_action_catalog(app.openapi(), include_host=True)}

        monkeypatch.setattr(_TaskClient, "request", request)
        assert main(["task", "create_project", "--input", source]) == 1
        assert message in capsys.readouterr().err

    @pytest.mark.parametrize("outcome", ["matching", "late", "wrong_root", "rejected", "legacy"])
    def test_task_recovers_creation_with_one_post(self, monkeypatch, tmp_path, capsys, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        actions = guided_action_catalog(app.openapi(), only="create_project", include_host=True)
        route = "/api/projects/creation/receipt"
        project = {"name": "Public fixture", "data_root": "/approved"}
        receipt = {
            **project, "id": "public-fixture", "description": "", "revision": 1, "integrity_status": "verified",
        }
        if outcome == "wrong_root":
            receipt["data_root"] = "/different"
        calls = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, path, body=None, *, timeout=None, creation_key=""):
            calls.append((method, path, body, creation_key))
            if path.startswith("/api/guided-task/actions"):
                result = {"enabled": True, "actions": actions}
                return result if outcome == "legacy" else {**result, "creation_receipt": route}
            if method == "POST":
                if outcome == "rejected":
                    raise HTTPError(path, 409, "different request", {}, BytesIO(b"Creation rejected"))
                if outcome == "legacy":
                    return receipt
                raise RemoteDisconnected("lost project creation")
            if outcome == "late" and len(calls) == 3:
                body = BytesIO(b'{"detail":{"code":"PROJECT_CREATION_NOT_FOUND"}}')
                raise HTTPError(path, 404, "pending", {}, body)
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        arguments = tmp_path / "project.json"
        arguments.write_text(json.dumps(project), encoding="utf-8")
        status = main(["task", "create_project", "--input", str(arguments), "--timeout", "0.6"])
        output = capsys.readouterr()
        key = calls[1][3]
        assert calls[:2] == [("GET", "/api/guided-task/actions?only=create_project&audience=host", None, ""),
                             ("POST", "/api/guided-task/projects", project, key)]
        if outcome == "legacy":
            assert status == 0 and not key and len(calls) == 2
        elif outcome == "rejected":
            assert status == 1 and len(calls) == 2 and "Creation rejected" in output.err
        else:
            assert len(key) == 32 and calls[2:] == [("GET", route, None, key)] * (2 if outcome == "late" else 1)
            if outcome == "wrong_root":
                assert status == 1 and not output.out and "does not match" in output.err
            else:
                assert status == 0 and json.loads(output.out) == {**receipt, "creation_recovered": True}

    def test_task_reads_a_saved_creation_key_in_a_fresh_session(self, monkeypatch, capsys):
        from fnirs_flow.cli_task import _TaskClient

        calls = []
        route = "/api/projects/creation/receipt"
        key = "saved-project-key-01"
        receipt = {"id": "saved-project", "integrity_status": "verified"}

        def request(self, method, path, *, timeout=None, creation_key=""):
            calls.append((method, path, creation_key))
            if path.startswith("/api/guided-task/actions"):
                return {"enabled": True, "actions": [], "creation_receipt": route}
            return receipt

        monkeypatch.setattr(_TaskClient, "request", request)
        assert main(["task", "recover_project_creation", "--creation-key", key]) == 0
        assert calls == [("GET", "/api/guided-task/actions?only=create_project&audience=host", ""), ("GET", route, key)]
        assert json.loads(capsys.readouterr().out) == {**receipt, "creation_recovered": True}

    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_batch_preflight_sends_ordered_record_ids_in_one_get(self, monkeypatch, tmp_path, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        calls = []
        catalog = guided_action_catalog(app.openapi(), only="read_task_state")
        result = {"project_id": "p1", "revision": 4, "inspections": [{"record_id": "b"}, {"record_id": "a"}]}

        def request(self, method, path, *, timeout=None):
            calls.append((method, path))
            if path.startswith("/api/guided-task/actions"):
                return {"enabled": True, "actions": catalog}
            return result

        monkeypatch.setattr(_TaskClient, "request", request)
        payload = tmp_path / "preflight.json"
        payload.write_text(json.dumps({"record_ids": ["b", "a"]}))
        args = ["task", "read_task_state", "--project-id", "p1", "--input", str(payload)]
        assert main(args) == 0
        assert calls == [
            ("GET", "/api/guided-task/actions?only=read_task_state"),
            ("GET", "/api/projects/p1/guided-task?record_ids=b&record_ids=a"),
        ]
        assert json.loads(capsys.readouterr().out) == result
        payload.write_text(json.dumps({"record_id": "b", "record_ids": ["a"]}))
        assert main(args) == 1
        assert "distinct, nonempty IDs" in capsys.readouterr().err
        assert len(calls) == 3 and calls[-1][1].startswith("/api/guided-task/actions")

    def test_task_catalog_can_fit_the_terminal_and_select_one_action(self, monkeypatch, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        catalog = {"enabled": True, "actions": guided_action_catalog(app.openapi())}
        queries = []

        def request(self, method, path, *, timeout=None):
            queries.append((method, path))
            return catalog

        monkeypatch.setattr(_TaskClient, "request", request)
        assert main(["task", "actions"]) == 0
        listing = capsys.readouterr().out
        assert len(listing.encode("utf-8")) < 8192
        expected = deepcopy(catalog)
        for row in expected["actions"]:
            function = row["tool"]["function"]
            function.pop("description")
            row["http"].pop("arguments")
            for field in function["parameters"]["properties"].values():
                if field.get("type") == "string" and field.get("enum"):
                    field.pop("type")
            if function["name"] in {
                "prepare_task", "read_task_plan", "confirm_task", "read_confirmation", "read_preview", "read_formal",
                "recover_submission", "start_preview", "start_formal",
            }:
                view = function["parameters"]["properties"]["view"]
                assert view["default"] == "full"
                view["default"] = "receipt"
        assert json.loads(listing) == expected
        assert any(row["tool"]["function"]["name"] == "read_export" for row in expected["actions"])

        assert main(["task", "actions", "--only", "confirm_task"]) == 0
        [confirm] = json.loads(capsys.readouterr().out)["actions"]
        assert "approved_by" in confirm["http"]["arguments"]["body"]
        assert "headers" not in confirm["http"]
        assert main(["task", "actions", "--only", "missing"]) == 1
        assert "Unknown guided action 'missing'" in capsys.readouterr().err
        assert queries == [
            ("GET", "/api/guided-task/actions"),
            ("GET", "/api/guided-task/actions?only=confirm_task"),
            ("GET", "/api/guided-task/actions?only=missing"),
        ]

    def test_task_host_overview_preserves_schemas_and_credentials_within_budget(self, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _list_actions

        actions = guided_action_catalog(app.openapi(), include_host=True)
        assert _list_actions({"enabled": True, "actions": actions}, None, None, include_host=True) == 0
        listing = capsys.readouterr().out
        assert len(listing.encode("utf-8")) < 8192
        items = {row["tool"]["function"]["name"]: row for row in json.loads(listing)["actions"]}
        assert len(items) == len(actions)
        assert "X-FNIRS-Operator-Token" in items["create_project"]["http"]["headers"]
        assert set(items["confirm_export"]["tool"]["function"]["parameters"]["required"]) == {"run_id", "review_id"}

    @pytest.mark.parametrize("enabled, selected", [(True, None), (True, "read_formal"), (False, None)])
    def test_task_catalog_output_matches_listing(self, monkeypatch, tmp_path, capsys, enabled, selected):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        catalog = {"enabled": enabled, "actions": guided_action_catalog(app.openapi()) if enabled else []}
        queries = []

        def request(self, method, path, *, timeout=None):
            queries.append((method, path))
            return catalog

        monkeypatch.setattr(_TaskClient, "request", request)
        args = ["task", "actions"]
        route = "/api/guided-task/actions"
        if selected:
            args += ["--only", selected]
            route += f"?only={selected}"
        assert main(args) == 0
        listing = capsys.readouterr().out.encode()
        destination = tmp_path / "actions.json"
        assert main([*args, "--output", str(destination)]) == 0
        saved = destination.read_bytes()
        if selected or not enabled:
            assert saved == listing
        else:
            full = json.loads(saved)["actions"]
            assert all("arguments" in row["http"] for row in full)
            assert [{k: v for k, v in row["http"].items() if k != "arguments"} for row in full] == [
                row["http"] for row in json.loads(listing)["actions"]
            ]
            assert all(row["tool"]["function"]["description"] for row in full)
        assert json.loads(capsys.readouterr().out) == {
            "enabled": enabled, "action_count": len(json.loads(listing)["actions"]),
            "details_status": "saved", "details_path": str(destination), "details_sha256": sha256(saved).hexdigest(),
        }
        assert queries == [("GET", route), ("GET", route)]

    @pytest.mark.parametrize("collision", ["existing", "during_fetch"])
    def test_task_catalog_output_preserves_existing_file(self, monkeypatch, tmp_path, capsys, collision):
        from fnirs_flow.cli_task import _TaskClient

        destination = tmp_path / "actions.json"
        calls = []

        def request(self, method, path, *, timeout=None):
            calls.append((method, path))
            destination.write_text("existing")
            return {"enabled": False, "actions": []}

        if collision == "existing":
            destination.write_text("existing")
        monkeypatch.setattr(_TaskClient, "request", request)
        assert main(["task", "actions", "--output", str(destination)]) == 1
        captured = capsys.readouterr()
        assert not captured.out
        assert "exists" in captured.err
        assert destination.read_text() == "existing"
        assert calls == ([] if collision == "existing" else [("GET", "/api/guided-task/actions")])

    def test_task_lists_one_saved_action_without_network_access(self, monkeypatch, tmp_path, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        catalog = {"enabled": True, "actions": guided_action_catalog(app.openapi())}
        calls = []

        def request(self, method, path, *, timeout=None):
            calls.append((method, path))
            return catalog

        monkeypatch.setattr(_TaskClient, "request", request)
        full = tmp_path / "actions.json"
        assert main(["task", "actions", "--output", str(full)]) == 0
        capsys.readouterr()
        assert main(["task", "actions", "--only", "read_formal"]) == 0
        live = capsys.readouterr().out
        arguments = ["task", "actions", "--only", "read_formal", "--from", str(full)]
        assert main(arguments) == 0
        assert capsys.readouterr().out == live
        filtered = tmp_path / "read-formal.json"
        assert main([*arguments, "--output", str(filtered)]) == 0
        ack = json.loads(capsys.readouterr().out)
        assert filtered.read_text() == live
        assert ack["action_count"] == 1 and ack["details_sha256"] == sha256(filtered.read_bytes()).hexdigest()
        assert calls == [("GET", "/api/guided-task/actions"), ("GET", "/api/guided-task/actions?only=read_formal")]

    @pytest.mark.parametrize("action, filters, payload, diagnostic", [
        ("create_project", [], "unreadable", "--from is supported"),
        ("actions", [], "unreadable", "--from is supported"),
        ("actions", ["--only", "missing"], '{"enabled":true,"actions":[]}', "Unknown guided action"),
        ("actions", ["--only", "bad"], '{"enabled":true,"actions":[{}]}', "invalid action definition"),
        ("actions", ["--only", "bad"], '{"enabled":"yes","actions":[]}', "enabled flag and an actions list"),
    ])
    def test_task_saved_catalog_rejects_invalid_input_without_http(
        self, monkeypatch, tmp_path, capsys, action, filters, payload, diagnostic,
    ):
        from fnirs_flow.cli_task import _TaskClient

        def reject_client(*args, **kwargs):
            raise AssertionError("A saved catalog must never construct the HTTP client.")

        monkeypatch.setattr(_TaskClient, "__init__", reject_client)
        catalog = tmp_path / "actions.json"
        catalog.write_text(payload)
        output = tmp_path / "definition.json"
        arguments = ["task", action, *filters, "--from", str(catalog)]
        if action == "actions":
            arguments += ["--output", str(output)]
        assert main(arguments) == 1
        assert diagnostic in capsys.readouterr().err
        assert not output.exists()

    @pytest.mark.parametrize("action, route, method", [
        ("prepare_task", "prepare", "POST"),
        ("read_task_plan", "plan", "GET"),
        ("read_confirmation", "confirmation", "GET"),
    ])
    @pytest.mark.parametrize("mode", ["receipt_default", "explicit_full", "legacy_server"])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_selects_a_plan_receipt_using_the_advertised_view(
        self, monkeypatch, tmp_path, capsys, action, route, method, mode,
    ):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        catalog = guided_action_catalog(app.openapi())
        entry = next(row for row in catalog if row["tool"]["function"]["name"] == action)
        expected_path = f"/api/projects/demo/guided-task/{route}"
        required = entry["tool"]["function"]["parameters"]["required"]
        values = {field: f"fixture-{field}" for field in required}
        body = dict(values) if method == "POST" else None
        if mode == "legacy_server":
            entry["http"]["arguments"]["query"].remove("view")
            del entry["tool"]["function"]["parameters"]["properties"]["view"]
        elif mode == "explicit_full":
            values["view"] = "full"
            expected_path += "?view=full"
        else:
            expected_path += "?view=receipt"

        def request(self, requested_method, path, data=None, *, timeout=None):
            if path == f"/api/guided-task/actions?only={action}":
                return {"enabled": True, "actions": catalog}
            assert (requested_method, path, data) == (method, expected_path, body)
            return {"accepted": True}

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = tmp_path / "arguments.json"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        assert main(["task", action, "--project-id", "demo", "--input", str(arguments)]) == 0
        assert json.loads(capsys.readouterr().out) == {"accepted": True}

    def test_bind_lists_supported_fields_without_dispatching_invalid_input(self, monkeypatch, tmp_path, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        catalog_path = "/api/guided-task/actions?only=bind_task_data"
        actions = guided_action_catalog(app.openapi(), only="bind_task_data")

        def request(self, method, path, body=None, *, timeout=None):
            assert (method, path, body) == ("GET", catalog_path, None)
            return {"enabled": True, "actions": actions}

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = tmp_path / "bind.json"
        arguments.write_text(json.dumps({"records": ["sub-01"], "data_path": "/another/data"}), encoding="utf-8")
        assert main(["task", "bind_task_data", "--project-id", "demo", "--input", str(arguments)]) == 1
        output = capsys.readouterr()
        assert not output.out
        assert "Missing: revision. Unknown: data_path, records. Allowed: revision." in output.err

    @pytest.mark.parametrize("view", [None, "full", "legacy"])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_uses_the_server_action_catalog(self, monkeypatch, tmp_path, capsys, view):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        calls = []
        actions = guided_action_catalog(app.openapi())
        if view == "legacy":
            lookup = next(row for row in actions if row["tool"]["function"]["name"] == "recover_submission")
            lookup["http"]["arguments"]["query"].remove("view")
            del lookup["tool"]["function"]["parameters"]["properties"]["view"]

        def request(self, method, path, body=None, *, timeout=None):
            calls.append((method, path, body))
            if path.startswith("/api/guided-task/actions?only="):
                return {"enabled": True, "actions": actions}
            return {"attempt_id": "attempt-01"}

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = tmp_path / "arguments.json"
        values = {"idempotency_key": "experiment 1&2"}
        if view == "full":
            values["view"] = "full"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        assert main(["task", "recover_submission", "--project-id", "demo", "--input", str(arguments)]) == 0
        assert calls == [
            ("GET", "/api/guided-task/actions?only=recover_submission", None),
            ("GET", "/api/projects/demo/guided-task/submission?idempotency_key=experiment+1%262"
             + ("" if view == "legacy" else f"&view={view or 'receipt'}"), None),
        ]
        assert capsys.readouterr().out == '{"attempt_id":"attempt-01"}\n'

        calls.clear()
        assert main(["task", "start_preview", "--project-id", "demo", "--input", str(arguments)]) == 1
        assert calls == [("GET", "/api/guided-task/actions?only=start_preview", None)]
        assert "confirmation_id" in capsys.readouterr().err

    @pytest.mark.parametrize("recover", [True, False])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_retries_action_discovery_before_reading_the_original_submission(
        self, monkeypatch, tmp_path, capsys, recover,
    ):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        catalog_path = "/api/guided-task/actions?only=recover_submission"
        lookup = "/api/projects/demo/guided-task/submission?idempotency_key=original%26key&view=receipt"
        receipt = {"attempt_id": "attempt-original"}
        requests = []
        now = 0.0

        def sleep_for(seconds):
            nonlocal now
            now += seconds

        def request(self, method, path, body=None, *, timeout=None):
            requests.append((method, path, body, timeout))
            if path == catalog_path:
                if len(requests) == 1 or not recover:
                    raise RemoteDisconnected("catalog interrupted")
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="recover_submission")}
            assert path == lookup
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep_for)
        arguments = tmp_path / "arguments.json"
        arguments.write_text('{"idempotency_key":"original&key"}', encoding="utf-8")
        code = main(["task", "recover_submission", "--timeout", "0.6", "--project-id", "demo",
                     "--input", str(arguments)])
        output = capsys.readouterr()
        assert requests[:2] == [("GET", catalog_path, None, pytest.approx(0.6)),
                               ("GET", catalog_path, None, pytest.approx(0.35))]
        if recover:
            assert code == 0 and json.loads(output.out) == receipt
            assert requests[2:] == [("GET", lookup, None, pytest.approx(0.6))]
        else:
            assert code == 1 and not output.out and "Action discovery timed out" in output.err
            assert len(requests) == 2

    @pytest.mark.parametrize(("action", "values", "path"), [
        ("recover_submission", {"idempotency_key": "original&key", "view": "receipt"},
         "/api/projects/demo/guided-task/submission?idempotency_key=original%26key&view=receipt"),
        ("read_export", {"run_id": "attempt-original"},
         "/api/projects/demo/guided-task/export-package?run_id=attempt-original"),
    ])
    @pytest.mark.parametrize("outcome", [
        "recovered", "deadline", "late_response", "wrong_project", "wrong_lookup", 401, 403, 404, 409,
    ])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_retries_the_same_standalone_recovery_read(
        self, monkeypatch, tmp_path, capsys, action, values, path, outcome,
    ):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        catalog_path = f"/api/guided-task/actions?only={action}"
        catalog = guided_action_catalog(app.openapi(), only=action)
        receipt = {"project_id": "demo", "snapshot_id": "snap-1"}
        if outcome == "wrong_project":
            receipt["project_id"] = "other-project"
        if action == "recover_submission":
            receipt["attempt_id"] = "attempt-original"
            key = "different" if outcome == "wrong_lookup" else values["idempotency_key"]
            receipt["submission_digest"] = sha256(key.encode()).hexdigest()
        else:
            run_id = "different" if outcome == "wrong_lookup" else values["run_id"]
            receipt.update(run_id=run_id, verified=True, contents=["action_attempt.json"])
        requests = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, url, body=None, *, timeout=None):
            nonlocal now
            requests.append((method, url, body, timeout))
            if url == catalog_path:
                return {"enabled": True, "actions": catalog}
            if len(requests) == 2 or outcome == "deadline":
                raise RemoteDisconnected("lost receipt")
            if isinstance(outcome, int):
                raise HTTPError(url, outcome, "rejected", {}, BytesIO(b"saved receipt unavailable"))
            if outcome == "late_response":
                now += timeout + 0.01
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        arguments = tmp_path / "arguments.json"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        status = main(["task", action, "--project-id", "demo", "--input", str(arguments), "--timeout", "0.6"])
        output = capsys.readouterr()
        assert requests == [
            ("GET", catalog_path, None, pytest.approx(0.6)),
            ("GET", path, None, pytest.approx(0.6)),
            ("GET", path, None, pytest.approx(0.35)),
        ]
        if outcome == "recovered":
            assert status == 0 and json.loads(output.out) == receipt
        else:
            assert status == 1 and not output.out
            if outcome in {"deadline", "late_response"}:
                assert f"Use 'task {action}' with the same project and" in output.err
                assert next(iter(values)) in output.err
            elif outcome in {"wrong_project", "wrong_lookup"}:
                assert "does not match the requested project" in output.err
            else:
                assert output.err == "saved receipt unavailable\n"

    @pytest.mark.parametrize("outcome", ["recovered", "deadline", 401, 404])
    def test_task_retries_history_with_the_original_cursor(self, monkeypatch, tmp_path, capsys, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        catalog = guided_action_catalog(app.openapi(), only="read_task_history")
        catalog_path = "/api/guided-task/actions?only=read_task_history"
        history_path = "/api/projects/demo/guided-task/history?before=previous%26Page"
        page = {"project_id": "demo", "attempts": [{"attempt_id": "historical"}], "next_before": None}
        requests = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, path, body=None, *, timeout=None):
            requests.append((method, path, body, timeout))
            if path == catalog_path:
                return {"enabled": True, "actions": catalog}
            if len(requests) == 2 or outcome == "deadline":
                raise RemoteDisconnected("history interrupted")
            if isinstance(outcome, int):
                raise HTTPError(path, outcome, "rejected", {}, BytesIO(b"History read rejected"))
            return page

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        arguments = tmp_path / "arguments.json"
        arguments.write_text('{"before":"previous&Page"}', encoding="utf-8")
        status = main(["task", "read_task_history", "--project-id", "demo", "--input", str(arguments),
                       "--timeout", "0.6"])
        output = capsys.readouterr()
        assert requests == [
            ("GET", catalog_path, None, pytest.approx(0.6)),
            ("GET", history_path, None, pytest.approx(0.6)),
            ("GET", history_path, None, pytest.approx(0.35)),
        ]
        if outcome == "recovered":
            assert status == 0 and json.loads(output.out) == page
        else:
            assert status == 1 and not output.out
            expected = ("Retry 'task read_task_history' with the same project and arguments"
                        if outcome == "deadline" else "History read rejected")
            assert expected in output.err

    @pytest.mark.parametrize(("action", "record_arg", "scope"), [
        ("start_preview", "record_id", "preview:source"),
        ("start_formal", "preview_id", "formal:source"),
    ])
    @pytest.mark.parametrize("view", [None, "receipt", "full", "legacy"])
    @pytest.mark.parametrize("lookup_result", [
        "matching", "late", "deadline", "interrupted_read", "truncated_pending", "read_deadline",
        "wrong-confirmation", "interrupted_wrong_confirmation", "missing", "rejected",
    ])
    def test_task_recovers_an_interrupted_submission_without_replaying_post(
        self, monkeypatch, tmp_path, capsys, action, record_arg, scope, lookup_result, view,
    ):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        observed = []
        timeouts = []
        now = 0.0
        key = "original key &1"
        wrong_confirmations = {"wrong-confirmation", "interrupted_wrong_confirmation"}
        interrupted_reads = {"interrupted_read", "interrupted_wrong_confirmation"}
        receipt = {
            "attempt_id": "attempt-original",
            "project_id": "demo",
            "confirmation_id": "different" if lookup_result in wrong_confirmations else "approved",
            "submission_digest": sha256(key.encode()).hexdigest(),
            "submission_scope": scope,
        }
        actions = guided_action_catalog(app.openapi(), only=action)
        if view == "legacy":
            actions[0]["http"]["arguments"]["query"].remove("view")
            del actions[0]["tool"]["function"]["parameters"]["properties"]["view"]

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, path, body=None, *, timeout=None):
            observed.append((method, path))
            if path == f"/api/guided-task/actions?only={action}":
                return {"enabled": True, "actions": actions}
            if method == "POST":
                if lookup_result == "rejected":
                    raise HTTPError(path, 409, "scope conflict", {}, None)
                raise RemoteDisconnected("lost response")
            timeouts.append(timeout)
            if lookup_result == "read_deadline" or (lookup_result in interrupted_reads and len(timeouts) == 1):
                raise RemoteDisconnected("receipt read disconnected")
            if lookup_result == "truncated_pending" and len(timeouts) == 1:
                raise HTTPError(path, 404, "truncated receipt error", {}, _TruncatedBody())
            if lookup_result == "missing":
                raise HTTPError(path, 404, "missing", {}, None)
            if lookup_result == "deadline" or (lookup_result == "late" and len(timeouts) == 1):
                response = BytesIO(b'{"detail":{"code":"TASK_SUBMISSION_NOT_FOUND"}}')
                raise HTTPError(path, 404, "No receipt yet", {}, response)
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        args = tmp_path / "submission.json"
        submission = {record_arg: "source", "confirmation_id": "approved", "idempotency_key": key}
        if view in {"receipt", "full"}:
            submission["view"] = view
        args.write_text(json.dumps(submission))
        status = main(["task", action, "--project-id", "demo", "--input", str(args), "--timeout", "0.6"])
        output = capsys.readouterr()
        assert [method for method, _ in observed].count("POST") == 1
        suffix = "" if view == "legacy" else f"?view={view or 'receipt'}"
        expected_path = "previews" if action == "start_preview" else "runs"
        assert observed[1] == ("POST", f"/api/projects/demo/guided-task/{expected_path}{suffix}")
        if lookup_result == "rejected":
            assert status == 1 and len(observed) == 2
            assert "409" in output.err
            return
        delayed = {"late", "deadline", "truncated_pending", "read_deadline"} | interrupted_reads
        reads = 2 if lookup_result in delayed else 1
        request = (
            "GET", "/api/projects/demo/guided-task/submission?idempotency_key=original+key+%261"
            + ("" if view == "legacy" else f"&view={view or 'receipt'}"),
        )
        assert observed[2:] == [request] * reads
        assert timeouts == pytest.approx([0.6, 0.35][:reads])
        if lookup_result in {"matching", "late", "interrupted_read", "truncated_pending"}:
            assert status == 0 and json.loads(output.out) == {**receipt, "submission_recovered": True}
        else:
            assert status == 1 and not output.out
            expected = {"deadline": "Timed out", "read_deadline": "Timed out", "missing": "recover_submission"}.get(
                lookup_result, "does not match",
            )
            assert expected in output.err

    @pytest.mark.parametrize("outcome", [
        "saved", "pending", "timeout", "wrong_mode", "later_revision", "wrong_project", "wrong_digest",
    ])
    def test_task_recovers_only_matching_fresh_startup(self, monkeypatch, tmp_path, capsys, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        action = "start_guided_task"
        catalog_path = f"/api/guided-task/actions?only={action}"
        path = "/api/projects/demo/guided-task"
        body = {"mode": "own", "revision": 3}
        state = {
            "active": True, "mode": "own", "revision": 4,
            "next_request": {"action": "bind_task_data", "method": "POST", "path": f"{path}/bind",
                             "body": {"revision": 4}},
        }
        if outcome == "wrong_mode":
            state["mode"] = "example"
        elif outcome == "later_revision":
            state["revision"] = 5
        elif outcome == "wrong_project":
            state["next_request"]["path"] = "/api/projects/other/guided-task/bind"
        elif outcome == "wrong_digest":
            state["guided_write_sha256"] = "a" * 64
        calls = []
        timeouts = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, requested_path, data=None, *, timeout=None):
            calls.append((method, requested_path, data))
            if requested_path == catalog_path:
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
            if method == "POST":
                raise RemoteDisconnected("lost response")
            timeouts.append(timeout)
            if outcome == "timeout" or (outcome == "pending" and len(timeouts) == 1):
                return {"active": False, "revision": 3}
            return state

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        arguments = tmp_path / "start.json"
        arguments.write_text(json.dumps(body), encoding="utf-8")
        status = main(["task", action, "--project-id", "demo", "--input", str(arguments), "--timeout", "0.6"])
        out = capsys.readouterr()
        reads = 2 if outcome in {"pending", "timeout"} else 1
        assert calls == [("GET", catalog_path, None), ("POST", path, body)] + [("GET", path, None)] * reads
        assert timeouts == pytest.approx([0.6, 0.35][:reads])
        if outcome in {"saved", "pending"}:
            assert status == 0 and json.loads(out.out) == {"startup_state_recovered": True, **state}
        else:
            assert status == 1 and not out.out and "read_task_state" in out.err
            assert ("Timed out" if outcome == "timeout" else "does not match") in out.err

    @pytest.mark.parametrize("outcome", [
        "recovered", "late", "missing", "stale", "wrong_project", "wrong_approver", "late_wrong_approver", "wrong_plan",
        "wrong_preview", "wrong_formal", "lookup_error", "lookup_denied", "transient_lookup", "rejected",
    ])
    def test_task_recovers_confirmation_only_for_the_approved_scope(self, monkeypatch, tmp_path, capsys, outcome):
        from fnirs_flow import cli_task

        review_path = "/api/projects/demo/guided-task/plan?view=receipt"
        path = "/api/projects/demo/guided-task/confirmation?view=receipt"
        body = {"plan_id": "a" * 64, "approved_by": "Researcher",
                "preview_record_id": "record-1", "formal_record_ids": ["record-1", "record-2"]}
        review = {**{key: value for key, value in body.items() if key != "approved_by"},
                  "execution_plan_sha256": "b" * 64}
        saved = {
            "confirmation_id": "confirmed", "project_id": "demo", "approved_by": "Researcher",
            "plan": dict(review),
        }
        receipt = {"status": "current", "confirmation": saved, "revision": 15}
        if outcome == "missing":
            receipt.update(status="missing", confirmation=None)
        elif outcome == "stale":
            receipt["status"] = "stale"
        elif outcome == "wrong_project":
            saved["project_id"] = "other"
        elif outcome in {"wrong_approver", "late_wrong_approver"}:
            saved["approved_by"] = "Other researcher"
        elif outcome == "wrong_plan":
            saved["plan"]["plan_id"] = "different"
        elif outcome == "wrong_preview":
            saved["plan"]["preview_record_id"] = "record-2"
        elif outcome == "wrong_formal":
            saved["plan"]["formal_record_ids"] = ["record-1"]
        calls = []
        timeouts = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, requested_path, data=None, *, timeout=None):
            calls.append((method, requested_path, data))
            if requested_path == review_path:
                return review
            if method == "POST":
                if outcome == "rejected":
                    raise HTTPError(requested_path, 409, "approval stale", {}, None)
                raise RemoteDisconnected("lost response")
            timeouts.append(timeout)
            if outcome == "lookup_denied":
                raise HTTPError(requested_path, 403, "denied", {}, None)
            if outcome == "lookup_error" or outcome == "transient_lookup" and len(timeouts) == 1:
                raise HTTPError(requested_path, 503, "unavailable", {}, None)
            if outcome in {"late", "late_wrong_approver"} and len(timeouts) == 1:
                return {"status": "missing", "confirmation": None}
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        args = tmp_path / "approval.json"
        args.write_text(json.dumps({**body, "project_id": "demo", "execution_plan_sha256": "b" * 64}), encoding="utf-8")
        status = main(["task", "confirm_task", "--project-id", "demo", "--approval", str(args), "--timeout", "0.6"])
        output = capsys.readouterr()
        assert calls[:2] == [("GET", review_path, None), ("POST", path, body)]
        two_reads = {"late", "late_wrong_approver", "missing", "lookup_error", "transient_lookup"}
        reads = 0 if outcome == "rejected" else 2 if outcome in two_reads else 1
        assert calls[2:] == [("GET", path, None)] * reads
        assert timeouts == pytest.approx([0.6, 0.35][:reads])
        if outcome in {"recovered", "late", "transient_lookup"}:
            assert status == 0 and json.loads(output.out) == {**receipt, "confirmation_recovered": True}
            assert output.out.startswith('{"confirmation_recovered":true,')
        else:
            assert status == 1 and not output.out
            assert ("409" if outcome == "rejected" else "read_confirmation") in output.err
            if outcome in {"missing", "lookup_error"}:
                assert "Timed out" in output.err

    @pytest.mark.parametrize("action", ["bind_task_data", "prepare_task"])
    @pytest.mark.parametrize("outcome", ["recovered", "wrong_write", "advanced", "deadline", "rejected"])
    def test_task_recovers_only_the_original_setup_write(self, monkeypatch, tmp_path, capsys, action, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.application.guided_writes import guided_write_sha256

        binding = action == "bind_task_data"
        path = "/api/projects/demo/guided-task"
        write_path = f"{path}/bind" if binding else f"{path}/prepare?view=receipt"
        catalog_path = f"/api/guided-task/actions?only={action}"
        values = {"revision": 4}
        if not binding:
            values.update(record_id="record-1", positive="left", negative="control", short_channel="apply")
        submitted = {**values, **({"data_path": None} if binding else {"omission_reason": ""})}
        digest = guided_write_sha256("demo", action, submitted)
        state = {"active": True, "revision": 6 if outcome == "advanced" else 5, "guided_write_sha256": digest}
        if outcome == "wrong_write":
            state["guided_write_sha256"] = guided_write_sha256("other-project", action, submitted)
        plan = {"revision": 5, "plan_id": "saved-plan", "preview_record_id": "record-1",
                "short_channel": "apply", "formal_record_ids": ["record-1"], "view": "receipt"}
        plan["next_request"] = {
            "action": "confirm_task", "method": "POST", "path": f"{path}/confirmation",
            "body": {key: plan[key] for key in ("plan_id", "preview_record_id", "formal_record_ids")},
        }
        combined_path = f"{path}/read/v1/preparation?view=receipt&base_revision=4&request_sha256={digest}"
        calls = []
        state_reads = 0
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, endpoint, data=None, *, timeout=None):
            nonlocal state_reads
            calls.append((method, endpoint, data, timeout))
            if endpoint == catalog_path:
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only=action)}
            if method == "POST":
                if outcome == "rejected":
                    raise HTTPError(endpoint, 409, "conflict", {}, BytesIO(b"Revision conflict"))
                raise RemoteDisconnected("write reply lost")
            if not binding and endpoint == combined_path:
                raise HTTPError(endpoint, 404, "Not Found", {}, BytesIO(b'{"detail":"Not Found"}'))
            if endpoint == path:
                state_reads += 1
                if state_reads == 1 or outcome == "deadline":
                    raise RemoteDisconnected("state reply lost")
                return state
            assert endpoint == f"{path}/plan?view=receipt"
            return plan

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        arguments = tmp_path / "setup.json"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        result = main(["task", action, "--project-id", "demo", "--input", str(arguments), "--timeout", "0.6"])
        captured = capsys.readouterr()
        assert calls[:2] == [("GET", catalog_path, None, pytest.approx(0.6)), ("POST", write_path, values, None)]
        expected_reads = [] if outcome == "rejected" else [
            ("GET", path, None, pytest.approx(0.6)), ("GET", path, None, pytest.approx(0.35)),
        ]
        if not binding and outcome != "rejected":
            expected_reads.insert(0, ("GET", combined_path, None, pytest.approx(0.6)))
        if not binding and outcome == "recovered":
            expected_reads.append(("GET", f"{path}/plan?view=receipt", None, pytest.approx(0.35)))
        assert calls[2:] == expected_reads
        if outcome == "recovered":
            expected = {"binding_recovered": True, **state} if binding else {"preparation_recovered": True, **plan}
            assert result == 0 and json.loads(captured.out) == expected
        else:
            message = "Revision conflict" if outcome == "rejected" else "No saved revision matches"
            assert result == 1 and not captured.out and message in captured.err

    @pytest.mark.parametrize("outcome", ["prepared", "pending", "transient", "wrong_project", "wrong_digest", "denied"])
    def test_task_recovers_preparation_in_one_scoped_read(self, monkeypatch, capsys, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.application.guided_writes import guided_write_sha256

        path = "/api/projects/demo/guided-task"
        values = {"revision": 4, "record_id": "record-1", "positive": "left", "negative": "control",
                  "short_channel": "apply"}
        digest = guided_write_sha256("demo", "prepare_task", {**values, "omission_reason": ""})
        combined = f"{path}/read/v1/preparation?view=receipt&base_revision=4&request_sha256={digest}"
        plan = {"revision": 5, "plan_id": "saved-plan", "preview_record_id": "record-1", "short_channel": "apply",
                "formal_record_ids": ["record-1"], "next_request": {"action": "confirm_task", "method": "POST",
                "path": f"{path}/confirmation", "body": {"plan_id": "saved-plan", "preview_record_id": "record-1",
                "formal_record_ids": ["record-1"]}}}
        receipt = {"project_id": "demo", "revision": 5, "status": "prepared", "request_sha256": digest, "plan": plan}
        if outcome == "wrong_project":
            receipt["project_id"] = "different-project"
        if outcome == "wrong_digest":
            receipt["request_sha256"] = "different-request"
        catalog = "/api/guided-task/actions?only=prepare_task"
        calls = []

        def request(self, method, endpoint, data=None, *, timeout=None):
            calls.append((method, endpoint))
            if endpoint == catalog:
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="prepare_task")}
            if method == "POST":
                assert endpoint == f"{path}/prepare?view=receipt" and data == values
                raise RemoteDisconnected("write reply lost")
            assert endpoint == combined
            if outcome == "denied":
                raise HTTPError(endpoint, 401, "denied", {}, BytesIO(b"Unauthorized"))
            if calls.count(("GET", combined)) == 1:
                if outcome == "pending":
                    return {"project_id": "demo", "revision": 4, "status": "pending",
                            "request_sha256": None, "plan": None}
                if outcome == "transient":
                    raise HTTPError(endpoint, 502, "unavailable", {}, BytesIO(b"Gateway error"))
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "sleep", lambda seconds: None)
        result = main(["task", "prepare_task", "--project-id", "demo", "--input", json.dumps(values)])
        captured = capsys.readouterr()
        reads = 2 if outcome in {"pending", "transient"} else 1
        assert calls == [("GET", catalog), ("POST", f"{path}/prepare?view=receipt")] + [("GET", combined)] * reads
        if outcome in {"prepared", "pending", "transient"}:
            assert result == 0 and json.loads(captured.out) == {"preparation_recovered": True, **plan}
        else:
            assert result == 1 and not captured.out
            assert ("Unauthorized" if outcome == "denied" else "No saved revision matches") in captured.err

    @pytest.mark.parametrize("outcome", [
        "recovered", "pending", "changed", "deadline", "missing", "project_missing",
        "invalid_package", "wrong_project", "wrong_run", "history_package", "history_evidence",
        "missing_contents", "rejected",
    ])
    def test_task_reads_export_after_a_lost_response(self, monkeypatch, tmp_path, capsys, outcome):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        export_path = "/api/projects/demo/guided-task/export-package"
        lookup_path = f"{export_path}?run_id=attempt-original"
        catalog_path = "/api/guided-task/actions?only=export_formal"
        receipt = {"project_id": "demo", "run_id": "attempt-original", "snapshot_id": "snap-1",
                   "verified": True, "package_path": "/saved/result.fnirsflow.zip",
                   "contents": ["action_attempt.json", "flow_snapshot.json"]}
        if outcome == "wrong_project":
            receipt["project_id"] = "other"
        if outcome == "wrong_run":
            receipt["run_id"] = "attempt-other"
        if outcome == "history_package":
            receipt["contents"].append("history/attempts.jsonl")
        if outcome in {"recovered", "history_evidence"}:
            receipt["run_evidence"] = {"include_history": outcome == "history_evidence",
                                       "result_table_count": 2, "result_tables_sha256": None}
        if outcome == "missing_contents":
            receipt.pop("contents")
        observed = []
        timeouts = []
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        def request(self, method, path, body=None, *, timeout=None):
            observed.append((method, path, body))
            if path == catalog_path:
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="export_formal")}
            if method == "POST":
                if outcome == "rejected":
                    raise HTTPError(path, 422, "incorrect run", {}, None)
                raise RemoteDisconnected("lost response")
            timeouts.append(timeout)
            if outcome == "missing":
                raise HTTPError(path, 404, "missing", {}, None)
            transient = {
                "pending": (404, "RUN_EXPORT_NOT_FOUND"),
                "changed": (409, "RUN_PACKAGE_CHANGED"),
                "deadline": (404, "RUN_EXPORT_NOT_FOUND"),
                "project_missing": (404, "PROJECT_NOT_FOUND"),
                "invalid_package": (409, "RUN_PACKAGE_INVALID"),
            }
            if outcome in transient and (len(timeouts) == 1 or outcome == "deadline"):
                status, code = transient[outcome]
                response = BytesIO(json.dumps({"detail": {"code": code}}).encode())
                raise HTTPError(path, status, code, {}, response)
            return receipt

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        monkeypatch.setattr(cli_task, "sleep", sleep)
        args = tmp_path / "export.json"
        args.write_text(json.dumps({"run_id": "attempt-original"}))
        status = main(["task", "export_formal", "--project-id", "demo", "--input", str(args), "--timeout", "0.6"])
        output = capsys.readouterr()
        assert observed[:2] == [
            ("GET", catalog_path, None), ("POST", export_path, {"run_id": "attempt-original"}),
        ]
        reads = 0 if outcome == "rejected" else 2 if outcome in {"pending", "changed", "deadline"} else 1
        assert observed[2:] == [("GET", lookup_path, None)] * reads
        assert timeouts == pytest.approx([0.6, 0.35][:reads])
        if outcome in {"recovered", "pending", "changed"}:
            assert status == 0 and json.loads(output.out) == {**receipt, "export_recovered": True}
        else:
            assert status == 1 and not output.out
            expected = {
                "deadline": "Timed out",
                "missing": "read_export",
                "project_missing": "read_export",
                "invalid_package": "read_export",
                "history_package": "verified single-run contents",
                "history_evidence": "single-run scope",
                "missing_contents": "verified single-run contents",
                "rejected": "422",
            }.get(outcome, "could not be matched")
            assert expected in output.err

    @pytest.mark.parametrize("mode", ["receipt_default", "explicit_full", "legacy_server"])
    @pytest.mark.parametrize("terminal", ["completed", "partial", "failed", "cancelled"])
    @pytest.mark.parametrize("wait", [False, True])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_reads_the_product_terminal_status(self, monkeypatch, tmp_path, capsys, terminal, mode, wait):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        statuses = iter(["queued", "running", terminal] if wait else [terminal])
        waits = []
        catalog = guided_action_catalog(app.openapi())
        expected_path = "/api/projects/demo/guided-task/previews/attempt-01"
        if mode == "legacy_server":
            entry = next(entry for entry in catalog if entry["tool"]["function"]["name"] == "read_preview")
            entry["http"]["arguments"]["query"].remove("view")
            del entry["tool"]["function"]["parameters"]["properties"]["view"]
        else:
            expected_path += "?view=full" if mode == "explicit_full" else "?view=receipt"

        def request(self, method, path, body=None, *, timeout=None):
            if path == "/api/guided-task/actions?only=read_preview":
                return {"enabled": True, "actions": catalog}
            assert (method, path, body) == ("GET", expected_path, None)
            assert 0 < timeout <= 5
            return {"attempt_id": "attempt-01", "status": next(statuses)}

        monkeypatch.setattr(_TaskClient, "request", request)
        monkeypatch.setattr("fnirs_flow.cli_task.sleep", waits.append)
        arguments = tmp_path / "arguments.json"
        values = {"attempt_id": "attempt-01"}
        if mode == "explicit_full":
            values["view"] = "full"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        wait_args = ["--wait"] if wait else []
        assert main(["task", "read_preview", *wait_args, "--timeout", "5", "--project-id", "demo",
                     "--input", str(arguments)]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == terminal
        assert waits == ([1, 1] if wait else [])

    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_saves_full_status_and_prints_its_next_request(self, monkeypatch, tmp_path, capsys):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        calls = []
        detail = {
            "attempt_id": "attempt-01", "project_id": "demo", "status": "completed",
            "next_request": {"action": "export_formal", "body": {"run_id": "attempt-01"}},
            "details_request": {"action": "read_formal", "method": "GET",
                                "path": "/api/projects/demo/guided-task/attempts/attempt-01",
                                "arguments": {"attempt_id": "attempt-01", "view": "full"}},
            "result": {"total_runs": 1, "successful": 1, "failed": 0, "runs": [{
                "run_id": "record-01", "status": "completed", "output": "x" * 20000,
                "atom_results": [{"atom_id": "guided_short_channel", "status": "completed"}],
            }]},
        }

        def request(self, method, path, body=None, *, timeout=None):
            calls.append((method, path))
            if path.startswith("/api/guided-task/actions?"):
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="read_formal")}
            return detail

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = tmp_path / "arguments.json"
        arguments.write_text(json.dumps(detail["details_request"]["arguments"]), encoding="utf-8")
        output = tmp_path / "details.json"
        command = ["task", "read_formal", "--wait", "--project-id", "demo", "--input", str(arguments),
                   "--output", str(output)]
        assert main(command) == 0
        stdout = capsys.readouterr().out
        assert json.loads(stdout) == {
            "details_path": str(output), "attempt_id": "attempt-01", "project_id": "demo", "status": "completed",
            "next_request": detail["next_request"], "details_request": detail["details_request"], "result": {
                "total_runs": 1, "successful": 1, "failed": 0, "failure_ids": [],
                "runs": [{"run_id": "record-01", "status": "completed",
                          "short_channel_status": "completed", "failures": []}],
            },
        }
        assert json.loads(output.read_text()) == detail
        assert calls == [
            ("GET", "/api/guided-task/actions?only=read_formal"),
            ("GET", "/api/projects/demo/guided-task/attempts/attempt-01?view=full"),
        ]
        saved = output.read_bytes()
        assert main(command) == 1
        assert not capsys.readouterr().out and output.read_bytes() == saved

        arguments.write_text('{"attempt_id":"attempt-01","view":"receipt"}', encoding="utf-8")
        calls.clear()
        continued_output = tmp_path / "continued-details.json"
        assert main([*command[:-1], str(continued_output)]) == 0
        assert json.loads(capsys.readouterr().out)["attempt_id"] == "attempt-01"
        assert json.loads(continued_output.read_text()) == detail
        assert calls == [
            ("GET", "/api/guided-task/actions?only=read_formal"),
            ("GET", "/api/projects/demo/guided-task/attempts/attempt-01?view=full"),
        ]

        arguments.write_text('{"attempt_id":"attempt-01"}', encoding="utf-8")
        detail["result"] = {
            "total_runs": 120, "successful": 120, "failed": 0,
            "runs": [{"run_id": f"record-{i:03d}", "status": "completed"} for i in range(120)],
        }
        large_output = tmp_path / "many-records.json"
        assert main([*command[:-1], str(large_output)]) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["next_request"] == detail["next_request"]
        assert receipt["result"] == {"total_runs": 120, "successful": 120, "failed": 0}
        assert json.loads(large_output.read_text()) == detail

    @pytest.mark.parametrize("mode", ["legacy", "invalid_view", "receipt_only", "receipt_response"])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_file_mode_respects_the_available_full_view(self, monkeypatch, tmp_path, capsys, mode):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        actions = guided_action_catalog(app.openapi(), only="read_preview")
        action = actions[0]
        properties = action["tool"]["function"]["parameters"]["properties"]
        if mode == "legacy":
            del properties["view"]
            action["http"]["arguments"]["query"].remove("view")
        elif mode == "receipt_only":
            properties["view"]["enum"] = ["receipt"]
        status_path = "/api/projects/demo/guided-task/previews/attempt-01"
        if mode != "legacy":
            status_path += "?view=full"
        requests = []
        detail = {"attempt_id": "attempt-01", "project_id": "demo", "status": "completed"}
        if mode == "receipt_response":
            detail["view"] = "receipt"

        def request(self, method, path, body=None, *, timeout=None):
            assert method == "GET" and body is None
            requests.append(path)
            if path == "/api/guided-task/actions?only=read_preview":
                return {"enabled": True, "actions": actions}
            assert path == status_path
            return detail

        monkeypatch.setattr(_TaskClient, "request", request)
        args_file = tmp_path / "arguments.json"
        args_file.write_text(json.dumps({"attempt_id": "attempt-01",
                                         "view": "invalid" if mode == "invalid_view" else "receipt"}))
        output = tmp_path / "details.json"
        result = main(["task", "read_preview", "--project-id", "demo", "--input", str(args_file),
                       "--output", str(output)])
        captured = capsys.readouterr()
        assert requests == ["/api/guided-task/actions?only=read_preview"] + (
            [status_path] if mode in {"legacy", "receipt_response"} else []
        )
        if mode == "legacy":
            assert result == 0 and json.loads(output.read_text()) == detail
            return
        assert result == 1 and not output.exists() and not captured.out
        expected = {"invalid_view": "Invalid status view", "receipt_only": "does not offer the full status view",
                    "receipt_response": "server returned a brief receipt"}
        assert expected[mode] in captured.err

    @pytest.mark.parametrize("interrupted", [False, True])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_wait_stops_at_deadline_without_resubmitting(self, monkeypatch, tmp_path, capsys, interrupted):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        now = 0.0
        requests = []

        def request(self, method, path, body=None, *, timeout=None):
            requests.append((method, path))
            if path == "/api/guided-task/actions?only=read_formal":
                return {"enabled": True, "actions": guided_action_catalog(app.openapi())}
            if interrupted:
                raise RemoteDisconnected("status interrupted")
            return {"attempt_id": "attempt-01", "status": "running"}

        def sleep_for(seconds):
            nonlocal now
            now += seconds

        monkeypatch.setattr(_TaskClient, "request", request)
        monkeypatch.setattr("fnirs_flow.cli_task.monotonic", lambda: now)
        monkeypatch.setattr("fnirs_flow.cli_task.sleep", sleep_for)
        arguments = tmp_path / "arguments.json"
        arguments.write_text('{"attempt_id":"attempt-01"}', encoding="utf-8")
        assert main(["task", "read_formal", "--wait", "--timeout", "2", "--project-id", "demo",
                     "--input", str(arguments)]) == 1
        assert "same attempt ID" in capsys.readouterr().err
        assert requests[0] == ("GET", "/api/guided-task/actions?only=read_formal")
        assert requests[1:] == [("GET", "/api/projects/demo/guided-task/attempts/attempt-01?view=receipt")] * 2

    @pytest.mark.parametrize("wait", [False, True])
    @pytest.mark.parametrize("failure_kind", ["disconnect", "truncated", "unavailable", "forbidden_truncated"])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_retries_transport_losses_of_the_same_status(self, monkeypatch, tmp_path, capsys, failure_kind, wait):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        attempts = []
        waits = []
        result = {"attempt_id": "attempt-01", "status": "partial", "result": {"successful": 4, "failed": 1}}
        failure = {
            "disconnect": RemoteDisconnected("status response dropped"),
            "truncated": IncompleteRead(b'{"status"', 12),
            "unavailable": HTTPError("http://127.0.0.1/", 503, "API unavailable", {}, None),
            "forbidden_truncated": HTTPError("http://127.0.0.1/", 403, "Forbidden", {}, _TruncatedBody()),
        }[failure_kind]

        def request(self, method, path, body=None, *, timeout=None):
            if path == "/api/guided-task/actions?only=read_formal":
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="read_formal")}
            attempts.append((method, path, body))
            if len(attempts) == 1:
                raise failure
            return result

        monkeypatch.setattr(_TaskClient, "request", request)
        monkeypatch.setattr("fnirs_flow.cli_task.sleep", waits.append)
        arguments = tmp_path / "arguments.json"
        arguments.write_text('{"attempt_id":"attempt-01"}', encoding="utf-8")
        wait_args = ["--wait"] if wait else []
        code = main(["task", "read_formal", *wait_args, "--timeout", "5",
                     "--project-id", "demo", "--input", str(arguments)])
        expected_request = ("GET", "/api/projects/demo/guided-task/attempts/attempt-01?view=receipt", None)
        output = capsys.readouterr()
        if failure_kind == "forbidden_truncated":
            assert code == 1 and f"HTTP {failure.code}" in output.err and not output.out
            assert attempts == [expected_request] and not waits
        else:
            assert code == 0 and json.loads(output.out) == result
            assert attempts == [expected_request] * 2 and waits == ([1] if wait else [0.25])

    @pytest.mark.parametrize("wait", [False, True])
    @pytest.mark.parametrize("outcome", ["wrong_project", "wrong_attempt", "unknown_status", "late_response"])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_does_not_save_a_mismatched_or_late_status(self, monkeypatch, tmp_path, capsys, outcome, wait):
        from fnirs_flow import cli_task
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog

        now = 0.0
        status_path = "/api/projects/demo/guided-task/attempts/attempt-01?view=full"
        requests = []

        def request(self, method, path, body=None, *, timeout=None):
            nonlocal now
            if path == "/api/guided-task/actions?only=read_formal":
                return {"enabled": True, "actions": guided_action_catalog(app.openapi(), only="read_formal")}
            requests.append((method, path))
            if outcome == "late_response":
                now += timeout + 0.01
            return {
                "attempt_id": "different" if outcome == "wrong_attempt" else "attempt-01",
                "project_id": "different" if outcome == "wrong_project" else "demo",
                "status": "unknown" if outcome == "unknown_status" else "completed",
            }

        monkeypatch.setattr(cli_task._TaskClient, "request", request)
        monkeypatch.setattr(cli_task, "monotonic", lambda: now)
        arguments = tmp_path / "arguments.json"
        arguments.write_text('{"attempt_id":"attempt-01","view":"receipt"}', encoding="utf-8")
        output = tmp_path / "details.json"
        wait_args = ["--wait"] if wait else []
        assert main(["task", "read_formal", *wait_args, "--timeout", "1", "--project-id", "demo",
                     "--input", str(arguments), "--output", str(output)]) == 1
        captured = capsys.readouterr()
        assert requests == [("GET", status_path)]
        assert not captured.out and not output.exists()
        expected = {"unknown_status": "unknown attempt status", "late_response": "timed out"}
        assert expected.get(outcome, "does not match the requested project and attempt ID") in captured.err

    @pytest.mark.parametrize(("action", "values"), [
        ("read_formal", {"attempt_id": "attempt-01"}),
        ("read_task_history", {"before": "attempt-02"}),
    ])
    @pytest.mark.usefixtures("legacy_guided_cli_reads")
    def test_task_does_not_send_a_write_for_a_read_action(self, monkeypatch, tmp_path, capsys, action, values):
        from fnirs_flow.api.app import app
        from fnirs_flow.api.guided_actions import guided_action_catalog
        from fnirs_flow.cli_task import _TaskClient

        actions = guided_action_catalog(app.openapi(), only=action)
        actions[0]["http"]["method"] = "POST"

        def request(self, method, path, *, timeout=None):
            assert (method, path) == ("GET", f"/api/guided-task/actions?only={action}")
            return {"enabled": True, "actions": actions}

        monkeypatch.setattr(_TaskClient, "request", request)
        arguments = tmp_path / "arguments.json"
        arguments.write_text(json.dumps(values), encoding="utf-8")
        assert main(["task", action, "--project-id", "demo", "--input", str(arguments)]) == 1
        captured = capsys.readouterr()
        assert "require a read-only route" in captured.err and not captured.out

    def test_validate_flow_success(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        result = main(["validate-flow", str(demo_path)])
        assert result == 0

    def test_validate_flow_invalid(self, tmp_path):
        bad_flow = tmp_path / "bad.json"
        bad_flow.write_text('{"schema_version": "0.1.0"}')
        result = main(["validate-flow", str(bad_flow)])
        assert result == 1

    def test_compile_flow(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        outdir = tmp_path / "compiled"
        result = main(["compile-flow", str(demo_path), "--outdir", str(outdir)])
        assert result == 0
        # Files are now in compiled/ subdirectory
        assert (outdir / "compiled" / "plan.json").exists()
        assert (outdir / "compiled" / "execution_dag.json").exists()

    def test_discover_dataset(self, tmp_path, mne_motor_recording):
        result = main(["discover-dataset", "mne-fnirs-motor", "--outdir", str(tmp_path)])
        assert result == 0
        manifest = json.loads((tmp_path / "compiled" / "data_manifest.json").read_text())
        assert manifest["files"][0]["path"] == mne_motor_recording.name

    def test_discover_unknown_dataset(self, tmp_path):
        result = main(["discover-dataset", "nonexistent", "--outdir", str(tmp_path)])
        assert result == 1

    def test_discover_accepts_explicit_local_data_root(self, tmp_path):
        data_root = tmp_path / "BIDS-NIRS-Tapping-master"
        data_root.mkdir()
        manifest = MagicMock(
            files=[],
            subject_session_runs=[],
            local_root="",
            runtime_local_root=str(data_root),
        )

        with patch(
            "fnirs_flow.application.data_use_cases.discover_dataset_to_workspace",
            return_value=manifest,
        ) as discover:
            result = main(
                [
                    "discover",
                    "bids-nirs-tapping",
                    "--outdir",
                    str(tmp_path / "out"),
                    "--data-root",
                    str(data_root),
                ]
            )

        assert result == 0
        discover.assert_called_once_with(
            "bids-nirs-tapping",
            str(tmp_path / "out"),
            data_root=str(data_root),
        )

    def test_run_returns_nonzero_when_all_runs_are_skipped(self, tmp_path):
        execution = ExecutionResult(
            total_runs=1,
            successful_runs=0,
            failed_runs=0,
            skipped_runs=1,
            run_results=[RunExecutionResult(run_id="sub-01", status="skipped")],
        )

        with patch(
            "fnirs_flow.application.execution_use_cases.execute_compiled_project",
            return_value=execution,
        ):
            result = main(["run", str(tmp_path), "--outdir", str(tmp_path)])

        assert result == 1

    def test_backends_output_is_ascii_safe(self, capsys):
        registry = MagicMock()
        registry.list_all.return_value = ["mne_nirs", "cedalion"]
        registry.is_available.side_effect = [True, False]
        registry.get.return_value = None

        with patch("fnirs_flow.adapters.backend_registry.get_registry", return_value=registry):
            assert main(["backends"]) == 0

        output = capsys.readouterr().out
        output.encode("ascii")
        assert "[OK] Available" in output
        assert "[--] Not Available" in output

    def test_dry_run(self, tmp_path):
        # Create minimal execution_dag.json for dry-run
        dag = {"nodes": [{"step_id": "s1"}], "execution_layers": [["s1"]]}
        (tmp_path / "execution_dag.json").write_text(json.dumps(dag))
        result = main(["dry-run", str(tmp_path), "--outdir", str(tmp_path / "dry")])
        assert result == 0

    def test_dry_run_missing_dag(self, tmp_path):
        result = main(["dry-run", str(tmp_path), "--outdir", str(tmp_path / "dry")])
        assert result == 1

    def test_dry_run_accepts_execution_entity_filters(self, tmp_path):
        dag = {"nodes": [{"step_id": "s1"}], "execution_layers": [["s1"]]}
        (tmp_path / "execution_dag.json").write_text(json.dumps(dag))
        (tmp_path / "data_manifest.json").write_text(
            json.dumps(
                {
                    "subject_session_runs": [
                        {"subject": "01", "task": "covert", "path": "a.snirf"},
                        {"subject": "01", "task": "overt", "path": "b.snirf"},
                    ]
                }
            )
        )

        result = main(
            [
                "dry-run",
                str(tmp_path),
                "--outdir",
                str(tmp_path / "dry"),
                "--task-label",
                "covert",
            ]
        )

        assert result == 0
        report = json.loads((tmp_path / "dry" / "derivatives" / "reports" / "run_report.json").read_text())
        assert report["total_runs"] == 1
        assert report["planned_runs"][0]["task"] == "covert"

    def test_dry_run_accepts_bids_prefixed_entity_filters(self, tmp_path):
        dag = {"nodes": [{"step_id": "s1"}], "execution_layers": [["s1"]]}
        (tmp_path / "execution_dag.json").write_text(json.dumps(dag))
        (tmp_path / "data_manifest.json").write_text(
            json.dumps(
                {
                    "subject_session_runs": [
                        {"subject": "01", "session": "pre", "task": "covert", "run": "01", "path": "a.snirf"},
                        {"subject": "02", "session": "post", "task": "overt", "run": "02", "path": "b.snirf"},
                    ]
                }
            )
        )

        result = main(
            [
                "dry-run",
                str(tmp_path),
                "--outdir",
                str(tmp_path / "dry"),
                "--participant-label",
                "sub-01",
                "--session-label",
                "ses-pre",
                "--task-label",
                "task-covert",
                "--run-label",
                "run-01",
            ]
        )

        assert result == 0
        report = json.loads((tmp_path / "dry/derivatives/reports/run_report.json").read_text())
        assert [run["run_id"] for run in report["planned_runs"]] == [
            "sub-01_ses-pre_task-covert_run-01"
        ]

    def test_generate_flow_draft_cli(self, tmp_path):
        out = tmp_path / "draft.json"
        result = main(["generate-flow-draft", "task", "--output", str(out)])
        assert result == 0
        assert out.exists()
        data = json.loads(out.read_text())
        assert data["flow_id"].startswith("draft-task-")
        assert "ai_generation" in data["metadata"]
        assert data["metadata"]["ai_generation"]["not_used_for_execution"]

    def test_run_continuous_vas_cli_dispatches_frozen_payload(self, tmp_path):
        payload = tmp_path / "vas.json"
        payload.write_text(json.dumps({"subject_ids": ["s1", "s2"]}), encoding="utf-8")
        output = tmp_path / "vas-derivatives"
        mocked = {
            "model_ids": ["M0-static", "M3", "M0-AR", "M4", "naive_persistence"],
            "config_hash": "a" * 64,
        }
        with patch("fnirs_flow.processed_hb.run_continuous_vas_models", return_value=mocked) as runner:
            result = main(["run-continuous-vas", "--input", str(payload), "--outdir", str(output)])
        assert result == 0
        runner.assert_called_once()
        kwargs = runner.call_args.kwargs
        assert kwargs["subject_ids"] == ["s1", "s2"]
        assert kwargs["n_permutations"] == 10000
        assert kwargs["n_bootstrap"] == 2000
        assert kwargs["outdir"] == str(output)
