"""Dispatch a reviewed single-file Atom without installing it or changing sys.path."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.registry.python_atoms import SOURCE_KEY, read_python_atom


def invoke_python_atom(content: str, entry: str, context: OperationContext) -> Any:
    # Use a distinct module per invocation, including simultaneous runs of the same Atom.
    name = "_fnirs_atom_" + uuid4().hex
    module = ModuleType(name)
    module.__file__ = "atom.py"
    sys.modules[name] = module
    try:
        exec(compile(content, module.__file__, "exec", dont_inherit=True), vars(module))
        function = getattr(module, entry, None)
        if not callable(function):
            raise ValueError(f"The Atom does not define a callable {entry}(context).")
        result = function(context)
        if result is None:
            raise ValueError(f"{entry}(context) did not return an output.")
        return result
    except SystemExit as exc:
        raise RuntimeError(f"The Python Atom attempted to exit with status {exc.code}.") from exc
    finally:
        sys.modules.pop(name, None)


def bind_python_source(atom: dict[str, Any], parameters: dict[str, Any]) -> None:
    """Only the compiled snapshot, never a configurable parameter, selects a version."""
    parameters.pop("_python_atom", None)
    snapshot = atom.get("template_snapshot") or {}
    digest = (snapshot.get("metadata") or {}).get(SOURCE_KEY)
    if digest:
        if atom.get("security_status") != "trusted":
            raise ValueError("Review and trust this Python Atom before executing it.")
        parameters["_python_atom"] = [atom.get("template_id"), digest]


def run_python_atom(directory: Path, identifier: str, operation: str, context: OperationContext) -> Any:
    bound = context.parameters.pop("_python_atom", None)
    if not bound or bound[0] != identifier:
        raise ValueError("This node has no matching Python Atom version. Add the registered Atom to the Flow.")
    content, template = read_python_atom(directory, bound[1], identifier, operation)
    return invoke_python_atom(content, template.implementation_callable or "execute", context)
