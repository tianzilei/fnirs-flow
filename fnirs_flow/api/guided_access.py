"""HTTP authorization for Guided Task operator actions and local data roots."""

from __future__ import annotations

from hmac import compare_digest
from pathlib import Path
from typing import Annotated

from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from fnirs_flow.api.error_responses import api_error
from fnirs_flow.application.guided_contract import GUIDED_OPERATOR_HEADER
from fnirs_flow.settings import Settings

_operator_auth = APIKeyHeader(name=GUIDED_OPERATOR_HEADER, scheme_name="GuidedOperator", auto_error=False)


def require_guided_operator(request: Request, supplied: Annotated[str | None, Security(_operator_auth)] = None) -> str:
    settings = request.app.state.settings
    token = supplied or request.headers.get(GUIDED_OPERATOR_HEADER, "")
    expected = settings.guided_operator_token.encode("utf-8")
    if (
        not settings.guided_operator_name or not expected
        or compare_digest(expected, settings.api_key.encode("utf-8"))
        or not compare_digest(token.encode("utf-8"), expected)
    ):
        raise api_error(
            403, "GUIDED_OPERATOR_REQUIRED", "This action requires the configured Guided Task operator credential.",
            "guided_task", recoverable=True,
            suggested_action="Ask the authorized operator to complete this action.",
        )
    return str(settings.guided_operator_name)


def resolve_authorized_data_root(value: str, settings: Settings) -> Path:
    """Accept existing absolute directories within the administrator's configured roots."""
    try:
        entered = Path(value.strip()).expanduser()
        if not value.strip() or not entered.is_absolute():
            raise ValueError("Select an absolute local data folder.")
        resolved = entered.resolve()
    except (ValueError, OSError, RuntimeError) as exc:
        raise api_error(
            422, "INVALID_DATA_ROOT", "Select a valid absolute local data folder.", "data_scope",
            recoverable=True, suggested_action="Select a folder authorized for this service.",
        ) from exc
    if not any(resolved.is_relative_to(root) for root in settings.allowed_path_roots):
        raise api_error(
            403, "DATA_ROOT_NOT_AUTHORIZED", "The data folder is outside the configured allowed roots.", "data_scope",
            recoverable=True, suggested_action="Select a folder covered by FNIRS_ALLOWED_PATH_ROOTS.",
        )
    if not resolved.is_dir():
        raise api_error(
            422, "INVALID_DATA_ROOT", "The data folder does not exist or is not a directory.", "data_scope",
            recoverable=True, suggested_action="Select an existing authorized data folder.",
        )
    return resolved
