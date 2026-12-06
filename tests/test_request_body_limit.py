"""Enforce the byte budget before downstream code consumes a request."""

import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from fnirs_flow.api import middleware
from fnirs_flow.settings import Settings


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("size,status", [(0, 200), (8, 200), (9, 413)])
def test_actual_body_budget(monkeypatch, chunked, size, status):
    monkeypatch.setattr(middleware, "MAX_BODY_BYTES", 8)
    app = FastAPI()
    app.add_middleware(middleware.RequestSizeLimitMiddleware)
    consumed = []

    @app.post("/body")
    async def consume(request: Request):
        consumed.append(await request.body())
        return {"size": len(consumed[-1])}

    content = (part for part in [b"x" * 3, b"x" * max(0, size - 3)]) if chunked and size else b"x" * size
    response = TestClient(app).post("/body", content=content)
    assert response.status_code == status
    assert bool(consumed) == (status == 200)
    if status == 200:
        assert response.json() == {"size": size}


@pytest.mark.parametrize("header", ["-1", "bad"])
def test_invalid_content_length_is_rejected(header):
    app = FastAPI()
    app.add_middleware(middleware.RequestSizeLimitMiddleware)
    assert TestClient(app).post("/body", content=b"", headers={"Content-Length": header}).status_code == 400


def test_declared_length_does_not_replace_actual_byte_count(monkeypatch):
    monkeypatch.setattr(middleware, "MAX_BODY_BYTES", 8)
    app = FastAPI()
    app.add_middleware(middleware.RequestSizeLimitMiddleware)
    response = TestClient(app).post("/body", content=(b"xxx" for _ in range(3)), headers={"Content-Length": "1"})
    assert response.status_code == 413


@pytest.mark.parametrize("api_key", ["", "test-key"])
def test_disconnect_before_request_body_reaches_router(api_key):
    app = FastAPI()
    middleware.configure_http_middleware(app, Settings(api_key=api_key))

    @app.post("/body")
    async def consume():
        pytest.fail("A disconnected request reached the router")

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/body",
        "client": ("127.0.0.1", 8000),
        "headers": [(b"host", b"127.0.0.1")] + ([(b"x-api-key", api_key.encode())] if api_key else []),
    }
    messages = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    assert messages == []
