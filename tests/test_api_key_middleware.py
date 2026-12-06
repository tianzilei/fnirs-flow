"""Authentication middleware regressions for API-key deployments."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from fnirs_flow.api.middleware import APIKeyAuthMiddleware, _api_key_matches


def _app(api_key: str) -> FastAPI:
    app = FastAPI()

    @app.get("/")
    async def root(request: Request):
        return {"ok": True}

    @app.get("/assets/app.js")
    async def asset():
        return {"ok": True}

    @app.get("/api/data")
    async def data():
        return {"ok": True}

    app.add_middleware(APIKeyAuthMiddleware, api_key=api_key)
    return app


def test_static_assets_do_not_require_the_api_key():
    client = TestClient(_app("secret"))

    assert client.get("/").status_code == 200
    assert client.get("/assets/app.js").status_code == 200


def test_api_paths_require_the_api_key():
    client = TestClient(_app("secret"))

    assert client.get("/api/data").status_code == 401
    assert client.get("/api/data", headers={"x-api-key": "wrong"}).status_code == 401
    assert client.get("/api/data", headers={"x-api-key": "secret"}).status_code == 200


def test_non_ascii_api_key_header_does_not_crash_comparison():
    # Starlette decodes header bytes as latin-1, so a non-ASCII byte reaches
    # the comparison as a non-ASCII str; str-vs-str compare_digest raises
    # TypeError on such values.
    assert _api_key_matches("s\u00e9cret", "secret") is False
    assert _api_key_matches("secret", "secret") is True
