"""Host/peer validation for keyless local API deployments."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from fnirs_flow.api.middleware import LocalOnlyWithoutAPIKeyMiddleware, is_loopback_host


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(LocalOnlyWithoutAPIKeyMiddleware, api_key="")

    @app.get("/api/projects")
    async def projects(request: Request) -> dict[str, str | None]:
        return {"host": request.headers.get("host")}

    return app


def test_keyless_middleware_rejects_dns_rebinding_host_header():
    client = TestClient(_app(), base_url="http://127.0.0.1")
    response = client.get("/api/projects", headers={"host": "evil.example:8000"})
    assert response.status_code == 403


def test_keyless_middleware_rejects_remote_peer():
    client = TestClient(_app(), base_url="http://127.0.0.1", client=("203.0.113.10", 1234))
    response = client.get("/api/projects", headers={"host": "127.0.0.1:8000"})
    assert response.status_code == 403


def test_keyless_middleware_allows_loopback_host_and_peer():
    client = TestClient(_app(), base_url="http://127.0.0.1")
    response = client.get("/api/projects", headers={"host": "127.0.0.1:8000"})
    assert response.status_code == 200


def test_none_host_is_not_treated_as_loopback():
    assert is_loopback_host(None) is False
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("[::1]") is False  # urlparse-style hostnames are unbracketed
    assert is_loopback_host("::1") is True
