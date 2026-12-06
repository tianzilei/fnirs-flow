"""HTTP middleware and local-only CORS policy for the API interface."""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Awaitable, Callable
from urllib.parse import urlparse, urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fnirs_flow.settings import Settings

MAX_BODY_BYTES = 10 * 1024 * 1024
PUBLIC_PATHS = {"/api/health", "/docs", "/openapi.json", "/redoc"}
DEFAULT_CORS_ORIGINS = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:8000",
]
CallNext = Callable[[Request], Awaitable[Response]]


def is_loopback_host(host: str | None) -> bool:
    """Return whether a host name or address is local.

    ``None`` is not trusted: a UDS deployment can report ``request.client is
    None`` even when the request came through a reverse proxy. Callers must
    treat it as remote.
    """
    if not host:
        return False
    normalized = host.strip().lower()
    if normalized in {"localhost", "testclient", "testserver"} or normalized.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _host_header_name(value: str | None) -> str | None:
    """Extract a hostname from a Host header, including bracketed IPv6."""
    if not value:
        return None
    try:
        parsed = urlsplit(f"//{value}")
        return parsed.hostname
    except ValueError:
        return None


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


class LocalOnlyWithoutAPIKeyMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, api_key: str) -> None:
        super().__init__(app)
        self.api_key = api_key

    async def dispatch(self, request: Request, call_next: CallNext) -> Response:
        if self.api_key or request.url.path in PUBLIC_PATHS:
            return await call_next(request)
        client_host = request.client.host if request.client else None
        host_header = _host_header_name(request.headers.get("host"))
        # Both checks are required. A loopback peer is not enough when a
        # browser reaches 127.0.0.1 through DNS rebinding (Host: evil.com);
        # a loopback Host is not enough when a reverse proxy forwards a remote
        # peer with client=None.
        if client_host is None or not is_loopback_host(host_header) or not is_loopback_host(client_host):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "Remote API access requires FNIRS_API_KEY. "
                        "Bind to localhost or set FNIRS_API_KEY before exposing the server."
                    )
                },
            )
        return await call_next(request)


def _api_key_matches(provided: str, expected: str) -> bool:
    """Constant-time comparison that tolerates non-ASCII header values."""
    return hmac.compare_digest(provided.encode("utf-8", "surrogateescape"), expected.encode("utf-8"))


class APIKeyAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, *, api_key: str) -> None:
        super().__init__(app)
        self.api_key = api_key

    async def dispatch(self, request: Request, call_next: CallNext) -> Response:
        api_key = self.api_key
        path = request.url.path
        if not api_key or path in PUBLIC_PATHS:
            return await call_next(request)
        # Static WebUI assets cannot attach an X-API-Key header from a browser;
        # only the JSON API is protected. Remote access still requires the key
        # because LocalOnlyWithoutAPIKeyMiddleware rejects non-loopback peers
        # whenever no key is configured.
        if not (path == "/api" or path.startswith("/api/")):
            return await call_next(request)
        provided = request.headers.get("x-api-key", "")
        if not _api_key_matches(provided, api_key):
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing API key"})
        return await call_next(request)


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
