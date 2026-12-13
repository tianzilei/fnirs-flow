"""Static inspection and integrity checks for single-file Python Atoms."""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

from fnirs_flow.registry.local_atoms import parse_local_method_atoms
from fnirs_flow.registry.node_library import MethodAtomTemplate

SOURCE_KEY = "python_source_sha256"


def fingerprint(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def source_path(directory: Path, digest: str) -> Path:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid Python Atom version.")
    return directory / ".python" / (digest + ".src")


def registration_path(directory: Path, identifier: str) -> Path:
    return directory / f"python-{fingerprint(identifier)[:32]}.json"


def inspect_python_atom(content: str, templates: list[MethodAtomTemplate], *, required: bool) -> bool:
    """Bind the implementation to this file. Parsing and compilation never run its statements."""
    tree = ast.parse(content, filename="atom.py")
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if not functions and not required:
        return False
    if len(templates) != 1:
        raise ValueError("Use one METHOD_ATOM declaration per Python implementation file.")
    template = templates[0]
    entry = template.implementation_callable or "execute"
    matches = [node for node in functions if node.name == entry]
    if len(matches) != 1 or not isinstance(matches[0], ast.FunctionDef):
        raise ValueError(f"Define one synchronous function named {entry}(context) in this file.")
    args = matches[0].args
    if (len(args.posonlyargs) + len(args.args) != 1 or args.vararg or args.kwarg
            or args.kwonlyargs):
        raise ValueError(f"Define {entry}(context) with exactly one positional argument.")
    compile(tree, "atom.py", "exec", dont_inherit=True)
    if template.default_execution_scope not in (None, "run"):
        raise ValueError("Single-file Python Atoms currently run once per recording. Use run scope.")
    template.operation = template.operation or template.atom_type
    template.implementation_module = template.implementation_module or "local_atom"
    template.implementation_callable = entry
    template.implementation_status = "implemented"
    template.metadata[SOURCE_KEY] = fingerprint(content)
    return True


def read_python_atom(directory: Path, digest: str, template_id: str, operation: str) -> tuple[str, MethodAtomTemplate]:
    path = source_path(directory, digest)
    try:
        content = path.read_bytes().decode("utf-8")
    except OSError as exc:
        raise ValueError(f"Python source version unavailable for {template_id}. Import the original .py file.") from exc
    if fingerprint(content) != digest:
        raise ValueError(f"Python source checksum mismatch for {template_id}.")
    templates = parse_local_method_atoms(Path("atom.py"), content)
    inspect_python_atom(content, templates, required=True)
    template = templates[0]
    if template.template_id != template_id or template.operation != operation:
        raise ValueError("The Python source does not match the selected Atom and operation.")
    return content, template
