"""Resolve native and imported preprocessing parameters for external exports."""

from typing import Any


def export_parameters(atom: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    kind = str(atom.get("atom_type") or atom.get("type", ""))
    if kind == "filtering":
        kind = "bandpass_filter"
    config = atom.get("config", {})
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise ValueError(f"{kind} config must be an object")
    params = config.copy()
    imported = params.pop("parameters", {})
    if not isinstance(imported, dict):
        raise ValueError(f"{kind} config.parameters must be an object")
    for key, value in imported.items():
        if key in params and params[key] != value:
            raise ValueError(f"Conflicting {kind} values in config.{key} and config.parameters.{key}")
        params[key] = value
    return kind, params
