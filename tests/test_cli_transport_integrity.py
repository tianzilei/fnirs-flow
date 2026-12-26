import json
import runpy
import sys
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit

import pytest

from fnirs_flow import cli_recordings as cli
from fnirs_flow import cli_transport as http


def test_cli_help_is_success(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["fnirs-flow", "--help"])
    monkeypatch.delitem(sys.modules, "fnirs_flow.cli", raising=False)
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("fnirs_flow.cli", run_name="__main__", alter_sys=True)
    assert caught.value.code == 0 and "prepare-nirs" in capsys.readouterr().out


def test_discovery_input_contract(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    for name in ["a.xyz", "a.hdr", "a.snirf", "missing"]:
        path = tmp_path / name
        if name != "missing":
            path.touch()
        with pytest.raises(ValueError):
            cli._records(path, True)
    out = tmp_path / "out"
    assert cli._batch(SimpleNamespace(command="prepare-nirs", source=empty, outdir=out)) == 1
    assert not out.exists()


@pytest.mark.parametrize(
    "changes,durations", [(True, []), (False, ["a=1", "a=2"]), (False, ["a=inf"]), (False, ["=2"])]
)
def test_no_partial_conversion_on_modified_source_or_bad_event_duration(tmp_path, monkeypatch, changes, durations):
    from fnirs_flow.acquisition import matlab_nirs, signals

    source = tmp_path / "test.nirs"
    source.write_bytes(b"before")

    def read(path, **opts):
        metadata = dict(source_sha256=signals.file_hash(path))
        if changes:
            path.write_bytes(b"after")
        return SimpleNamespace(metadata=metadata), None

    monkeypatch.setattr(matlab_nirs, "read_matlab_nirs", read)
    with pytest.raises(ValueError, match="NIRS_SOURCE_CHANGED|unique LABEL"):
        cli._convert(SimpleNamespace(position_unit="mm", duration=durations), source, tmp_path, "test")
    assert not list(tmp_path.glob("*.snirf"))


def test_origin_deadline_and_http_errors_are_not_silently_retried():
    for url, t in [("http://localhost/api", 1), ("http://localhost", float("nan"))]:
        with pytest.raises(ValueError):
            http.TaskClient(url, t)
    with pytest.raises(HTTPError) as caught:
        http._check_write_fallback(HTTPError("http://localhost", 409, "conflict", {}, BytesIO(b'{"detail":"wrong"}')))
    with caught.value as error:
        assert error.code == 409 and json.load(error)["detail"] == "wrong"


def test_transport_rejects_invalid_actions_before_submitting():
    def request(method, path, project, name="read", value="id"):
        catalog = {
            "actions": [
                {
                    "http": dict(method=method, path=path, arguments=dict(path=["id"], query=[], body=[])),
                    "tool": {"function": dict(name="read", parameters=dict(properties={"id": {}}, required=["id"]))},
                }
            ]
        }
        return http._request_for_action(catalog, name, project, {"id": value})

    route = "/api/projects/{project_id}/{id}"
    for args in [
        ("GET", route, "p", "other"),
        ("POST", "/other", "p"),
        ("GET", route, None),
        ("GET", route, "?"),
        ("GET", "/api/projects", "p"),
        ("GET", route, "p", "read", ".."),
    ]:
        with pytest.raises(ValueError):
            request(*args)


def test_long_poll_keeps_every_requested_record_in_order():
    def request(method, route, **kwargs):
        return {"pairs": parse_qsl(urlsplit(route).query, keep_blank_values=True)}

    client = SimpleNamespace(request=request, timeout=9)
    for wait in ["3", "-1", "nan", "1&wait_seconds=2"]:
        with pytest.raises(ValueError):
            http._read_with_retries(client, "/test?wait_seconds=" + wait, server_wait=2)
    result = http._read_with_retries(client, "/test?record_ids=a&record_ids=b&wait_seconds=1&empty=", server_wait=2)
    assert result["pairs"] == [("record_ids", "a"), ("record_ids", "b"), ("empty", ""), ("wait_seconds", "1.0")]


def test_large_evidence_is_kept_in_full_output_only(tmp_path):
    evidence = dict(result_table_count=4)
    assert http._export_evidence_summary(evidence) == evidence
    evidence.update(method_evidence={"confirmation_id": "c" * 9000})
    exported = dict(
        project_id="p", run_id="r", snapshot_id="s", package_path="result", verified=True, run_evidence=evidence
    )
    a = tmp_path / "export.json"
    result = http._save_export_details(exported, a, "p")
    assert json.loads(a.read_text()) == exported and "run_evidence" not in result
    b = tmp_path / "status.json"
    status = dict(export_status="available", export_receipt=exported)
    receipt = http._save_status_details(status, b, recovering_submission=True)
    assert json.loads(b.read_text()) == status and "run_evidence" not in receipt["export_receipt"]
    with pytest.raises(FileExistsError):
        http._save_task_state({}, b)
    assert json.loads(b.read_text()) == status
