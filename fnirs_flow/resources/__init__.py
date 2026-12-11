"""Immutable runtime resources bundled with fnirs-flow."""

import json
from importlib.resources import files
from pathlib import Path
from typing import Any, cast


def load_example_flow(filename: str) -> dict[str, Any]:
    """Read a canonical example from a source checkout or an installed wheel."""
    source = Path(__file__).resolve().parents[2] / "configs" / filename
    resource = source if source.is_file() else files("fnirs_flow.resources") / "example_flows" / filename
    return cast(dict[str, Any], json.loads(resource.read_text(encoding="utf-8")))
