"""Find nested optional modules without executing their package initializers."""

import importlib.machinery
import importlib.util


def module_exists(module_name: str, *, search_path: list[str] | None = None) -> bool:
    """Resolve each package search path without importing parent packages."""
    parts = module_name.split(".")
    try:
        spec = (importlib.util.find_spec(parts[0]) if search_path is None
                else importlib.machinery.PathFinder.find_spec(parts[0], search_path))
        for index in range(1, len(parts)):
            locations = getattr(spec, "submodule_search_locations", None)
            if not locations:
                return False
            spec = importlib.machinery.PathFinder.find_spec(".".join(parts[:index + 1]), locations)
        return spec is not None
    except (ImportError, AttributeError, ValueError):
        return False
