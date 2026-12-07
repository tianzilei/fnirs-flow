"""HTTP middleware and local-only CORS policy for the API interface."""

from __future__ import annotations

import hmac
import ipaddress
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fnirs_flow.settings import Settings

MAX_BODY_BYTES = 10 * 1024 * 1024
PUBLIC_PATHS = {"/api/health", "/docs", "/openapi.json", "/redoc"}
DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8000",
]


def is_loopback_host(host: str | None) -> bool:
    """Return whether a client host is local, including the test client."""
    if not host:
        return False
    normalized = host.strip().lower()
    if normalized in {"localhost", "testclient"} or normalized.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_cors_origin(origin: str) -> bool:
    """Allow only explicit local HTTP(S) origins."""
    if origin == "*":
        return False
    try:
        parsed = urlparse(origin)
        hostname = parsed.hostname or ""
        return parsed.scheme in {"http", "https"} and (
            hostname in {"localhost", "127.0.0.1", "::1"} or hostname.endswith(".localhost")
        )
    except (ValueError, AttributeError):
        return False


def configured_cors_origins(settings: Settings) -> list[str]:
    raw = settings.cors_origins or tuple(DEFAULT_CORS_ORIGINS)
    origins = [value for value in raw if validate_cors_origin(value)]
    return origins or list(DEFAULT_CORS_ORIGINS)


class RequestSizeLimitMiddleware:
    """Bound actual request bytes before routing or JSON parsing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        content_length = dict(scope.get("headers", [])).get(b"content-length")
        if content_length is not None:
            try:
                body_size = int(content_length)
            except ValueError:
                body_size = -1
            if body_size < 0:
                await JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header"})(
                    scope, receive, send
                )
                return
            if body_size > MAX_BODY_BYTES:
                await self._too_large(scope, receive, send)
                return

        messages: list[Message] = []
        received_bytes = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            received_bytes += len(message.get("body", b""))
            if received_bytes > MAX_BODY_BYTES:
                await self._too_large(scope, receive, send)
                return
            messages.append(message)
            if not message.get("more_body", False):
                break

        buffered = iter(messages)

        async def replay() -> Message:
            message = next(buffered, None)
            return message if message is not None else await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse(status_code=413, content={"detail": "Request body too large (max 10 MiB)"})(
            scope, receive, send
        )


class LocalOnlyWithoutAPIKeyMiddleware:
    def __init__(self, app: ASGIApp, *, api_key: str) -> None:
        self.app = app
        self.api_key = api_key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not self.api_key:
            request = Request(scope)
            peer = request.client.host if request.client else None
            try:
                host = urlparse(f"http://{request.headers.get('host', '')}").hostname
            except ValueError:
                host = None
            local_host = is_loopback_host(host) or (host == "testserver" and peer == "testclient")
            if request.url.path not in PUBLIC_PATHS and not (is_loopback_host(peer) and local_host):
                await JSONResponse(
                    status_code=403,
                    content={
                        "detail": (
                            "Remote API access requires FNIRS_API_KEY. "
                            "Bind to localhost or set FNIRS_API_KEY before exposing the server."
                        )
                    },
                )(scope, receive, send)
                return
        await self.app(scope, receive, send)


class APIKeyAuthMiddleware:
    def __init__(self, app: ASGIApp, *, api_key: str) -> None:
        self.app = app
        self.api_key = api_key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.api_key:
            request = Request(scope)
            path = request.url.path
            is_protected_api = (path == "/api" or path.startswith("/api/")) and path not in PUBLIC_PATHS
            received_key = request.headers.get("x-api-key", "").encode("latin-1")
            if is_protected_api and not hmac.compare_digest(received_key, self.api_key.encode("utf-8")):
                await JSONResponse(status_code=401, content={"detail": "Invalid or missing API key"})(
                    scope, receive, send,
                )
                return
        await self.app(scope, receive, send)


def configure_http_middleware(app: FastAPI, settings: Settings) -> None:
    """Register middleware in the same effective order as the legacy app module."""
    app.add_middleware(RequestSizeLimitMiddleware)
    app.add_middleware(LocalOnlyWithoutAPIKeyMiddleware, api_key=settings.api_key)
    app.add_middleware(APIKeyAuthMiddleware, api_key=settings.api_key)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=configured_cors_origins(settings),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["*"],
        expose_headers=["ETag"],
    )
