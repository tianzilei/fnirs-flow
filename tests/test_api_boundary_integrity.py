"""Keep API responses accurate when optional resources or request data are unavailable."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from starlette.requests import Request

from fnirs_flow.api import app as api
from fnirs_flow.api import error_responses as errors
from fnirs_flow.api import guided_actions, middleware, static, svg_sanitizer
from fnirs_flow.api.routers import progress, registry
from fnirs_flow.flow.atoms import BackendBinding
from fnirs_flow.registry import atom_templates


def test_one_store_under_racing_initializers(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_store", None)
    monkeypatch.setattr(api, "settings", replace(api.settings, project_store_dir=tmp_path / "store"))
    initialized = api.get_store()
    assert initialized.base_dir == tmp_path / "store"
    monkeypatch.setattr(api, "_store", None)
    lock = MagicMock()
    lock.__enter__.side_effect = lambda: setattr(api, "_store", initialized)
    monkeypatch.setattr(api, "_store_lock", lock)
    assert api.get_store() is initialized
    lock.__exit__.assert_called_once()


def test_only_project_local_inputs_open(monkeypatch, tmp_path):
    store = api.ProjectStore(tmp_path / "store")
    root = tmp_path / "data"
    root.mkdir()
    pid = store.create("A", data_root=str(root)).id
    local = root / "input"
    other = tmp_path / "unbound"
    local.touch()
    other.touch()
    monkeypatch.setattr(api, "_store", store)
    monkeypatch.setattr(api, "_configured_allowed_roots", lambda: [])
    assert api._resolve_allowed_local_file(str(local), pid, label="signal") == local
    for value, status in [(" ", 422), (root, 404), (other, 403)]:
        with pytest.raises(HTTPException) as exc:
            api._resolve_allowed_local_file(str(value), pid, label="signal")
        assert exc.value.status_code == status


def test_fallback_distinguishes_resources(monkeypatch, tmp_path):
    monkeypatch.setattr(static, "_dist_dir", lambda _: tmp_path)

    def get(name):
        return asyncio.run(static.serve_spa(None, name))

    assert get("../package").status_code == 403 and get("index").status_code == 503
    (tmp_path / "app.js").write_text("1+1")
    assert get("app.js").body == b"1+1" and get("app.js").media_type == "application/javascript"
    assert svg_sanitizer.sanitize_svg("<html></html>") == ""
    assert svg_sanitizer._unquote_attribute_value("  #plot ") == "#plot"


def test_replay_all_chunks_and_authenticate_local_api():
    scope = dict(type="http", path="/api/projects", headers=[], query_string=b"", method="POST")
    assert not middleware.is_loopback_host(None)
    assert not middleware.validate_cors_origin("*")
    app = AsyncMock()
    send = AsyncMock()
    asyncio.run(middleware.APIKeyAuthMiddleware(app, api_key="test-key")(scope, AsyncMock(), send))
    app.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == 401
    chunks = [dict(type="http.request", body=v, more_body=v == b"one") for v in [b"one", b"two"]]

    async def capture(scope, receive, send):
        assert await receive() == chunks[0]
        assert await receive() == chunks[1]

    receiver = AsyncMock(side_effect=chunks)
    asyncio.run(middleware.RequestSizeLimitMiddleware(capture)(scope, receiver, send))
    assert receiver.await_count == 2


@pytest.mark.parametrize(
    "extra", [{}, {"next_request": {"action": "bind"}}, {"next_request": "x" * 10000}, {"code": "\u96ea" * 10000}]
)
def test_oversized_task_diagnostic_keeps_safe_fields(extra):
    request = Request(dict(type="http", path="/api/guided-task", headers=[], query_string=b"", method="POST"))
    diagnostic = {"stage": "preview", "message": "x" * 10000, **extra}
    reply = asyncio.run(errors.task_http_error_handler(request, HTTPException(409, detail=diagnostic)))
    assert len(reply.body) < errors._TASK_ERROR_BYTES and reply.status_code == 409
    detail = json.loads(reply.body)["detail"]
    assert detail["stage"] == "preview"
    assert ("next_request" in detail) == isinstance(extra.get("next_request"), dict)
    invalid = RequestValidationError(
        [dict(loc=["body", i], type="missing", msg="required", input="private") for i in range(8)]
    )
    reply = asyncio.run(errors.task_validation_handler(request, invalid))
    assert len(json.loads(reply.body)["detail"]) == 7 and b"private" not in reply.body


def test_idle_heartbeat_and_close(monkeypatch):
    buffer = progress.ProgressBuffer(3)
    assert buffer.read_after("p", None) == (None, [])
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(progress_buffer=buffer)))

    async def run():
        events = await progress.progress_stream("p", req)
        return [item async for item in events.body_iterator]

    monkeypatch.setattr(progress.asyncio, "sleep", AsyncMock())
    messages = asyncio.run(run())
    assert messages[:-1] == [": heartbeat\n\n"] * 20
    assert json.loads(messages[-1].removeprefix("data: "))["reason"] == "idle_timeout"


def test_schema_keeps_open_request_fields(monkeypatch):
    monkeypatch.setattr(guided_actions, "_ACTIONS", [("sample", "POST", "/example", "open request")])
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "additionalProperties": True}
    content = {"application/json": {"schema": schema}}
    actions = guided_actions.guided_action_catalog(
        {"paths": {"/example": {"post": {"requestBody": {"content": content}}}}}
    )
    params = actions[0]["tool"]["function"]["parameters"]
    assert params.get("additionalProperties") is not False and "name" in params["properties"]


def test_template_with_unsupported_binding_is_not_executable(monkeypatch):
    template = atom_templates.create_method_atom_library().get("bandpass_filter").model_copy(deep=True)
    template.backend_binding = BackendBinding(backend_id="absent")
    library = atom_templates.MethodAtomLibrary()
    library.register(template)
    monkeypatch.setattr(atom_templates, "create_method_atom_library", lambda: library)
    entry = asyncio.run(registry.list_atom_templates(include_legacy=True))[0]
    assert entry["operation_contract"]["execution_route"] == "literature_candidate"
