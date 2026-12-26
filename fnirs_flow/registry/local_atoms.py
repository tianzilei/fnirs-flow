"""Static discovery of user-installed MethodAtom declarations.

Local declarations are data, not plugins executed during discovery. JSON files
contain one template object (or ``{"templates": [...]}``). Python files expose
the same literal data through a top-level ``METHOD_ATOM`` or ``METHOD_ATOMS``
assignment; the file is parsed with ``ast.literal_eval`` and is never imported.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from fnirs_flow.flow.atoms import MethodAtomOrigin
from fnirs_flow.infrastructure.filesystem import is_visible_data_file, sha256_file
from fnirs_flow.registry.node_library import MethodAtomTemplate

LOCAL_ATOM_HEADER = "METHOD_ATOM"
LOCAL_ATOMS_HEADER = "METHOD_ATOMS"
SUPPORTED_SUFFIXES = frozenset({".json", ".py"})


@dataclass
class LocalAtomDiscovery:
    templates: list[MethodAtomTemplate] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def default_local_atom_dir() -> Path:
    """Return the per-user installation directory for MethodAtoms."""
    return Path.home() / ".fnirsflow" / "atoms"


def local_atom_library_state(directory: str | Path) -> dict[str, Any]:
    """Return a deterministic fingerprint without creating the directory."""
    root = Path(directory).expanduser()
    files = sorted(
        (
            path
            for path in root.rglob("*")
            if is_visible_data_file(path, root=root) and path.suffix.lower() in SUPPORTED_SUFFIXES
        ),
        key=lambda path: path.as_posix().lower(),
    ) if root.is_dir() else []
    fingerprint = []
    for path in files:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        # A user may restore a calibration in place with its original mtime.
        # Keep unreadable paths in the discovery list for diagnostics.
        try:
            digest = sha256_file(path)
        except OSError:
            digest = None
        fingerprint.append([str(path), info.st_size, info.st_mtime_ns, info.st_ino, digest])
    return {
        "local_atoms_dir": str(root),
        "local_atom_files": [entry[0] for entry in fingerprint],
        "local_atom_fingerprint": fingerprint,
    }


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field in Atom declaration")
    return fields


def _python_declarations(path: Path, content: str) -> Any:
    tree = ast.parse(content, filename=str(path))
    declarations: list[Any] = []
    for node in tree.body:
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(
            isinstance(target, ast.Name)
            and target.id in {LOCAL_ATOM_HEADER, LOCAL_ATOMS_HEADER}
            for target in targets
        ):
            continue
        value = node.value
        if value is None:
            continue
        try:
            declaration = ast.literal_eval(value)
        except (ValueError, SyntaxError) as exc:
            raise ValueError(
                f"{path}: {LOCAL_ATOM_HEADER}/{LOCAL_ATOMS_HEADER} must be literal data"
            ) from exc
        # literal_eval has already validated the syntax, but constructing
        # the dict discards duplicate keys before a model can see them.
        for item in ast.walk(value):
            if isinstance(item, ast.Dict):
                keys = [ast.literal_eval(cast(ast.expr, key)) for key in item.keys]
                if not all(isinstance(key, str) for key in keys):
                    raise ValueError("Atom declaration keys must be strings")
                _unique_fields([(key, None) for key in keys])
        declarations.append(declaration)
    if not declarations:
        raise ValueError(f"{path}: missing {LOCAL_ATOM_HEADER} or {LOCAL_ATOMS_HEADER} declaration")
    return declarations[0] if len(declarations) == 1 else declarations


def _template_records(value: Any, path: Path) -> list[dict[str, Any]]:
    if isinstance(value, dict) and "templates" in value:
        value = value["templates"]
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{path}: declaration must be a template object or a list of template objects")
    return value


def load_local_method_atom_file(path: str | Path) -> list[MethodAtomTemplate]:
    source = Path(path)
    return parse_local_method_atoms(source, source.read_text(encoding="utf-8-sig"))


def parse_local_method_atoms(source: Path, content: str) -> list[MethodAtomTemplate]:
    """Read declarations from text without importing or executing the source."""
    if source.suffix.lower() == ".json":
        value = json.loads(content, object_pairs_hook=_unique_fields)
    elif source.suffix.lower() == ".py":
        value = _python_declarations(source, content)
    else:
        raise ValueError(f"Unsupported local MethodAtom file: {source}")

    # Both parsers accept overflowed literals (e.g. 1e999). Check before
    # model conversion can serialize non-finite configuration values as null.
    json.dumps(value, allow_nan=False)
    templates: list[MethodAtomTemplate] = []
    for raw in _template_records(value, source):
        record = dict(raw)
        implementation = record.pop("implementation", None)
        if implementation is not None:
            if not isinstance(implementation, str) or ":" not in implementation:
                raise ValueError(f"{source}: implementation must use 'module:callable' syntax")
            module_name, callable_name = implementation.split(":", 1)
            record["implementation_module"] = module_name.strip()
            record["implementation_callable"] = callable_name.strip()
            record.setdefault("implementation_status", "dependency_gated")
        record["origin"] = MethodAtomOrigin.IMPORTED.value
        metadata = dict(record.get("metadata") or {})
        metadata.update(
            {
                "local_atom_file": str(source),
                "local_atom_format": source.suffix.lower().lstrip("."),
            }
        )
        record["metadata"] = metadata
        templates.append(MethodAtomTemplate.model_validate(record))
    return templates


def discover_local_method_atom_templates(directory: str | Path) -> LocalAtomDiscovery:
    state = local_atom_library_state(directory)
    result = LocalAtomDiscovery(files=list(state["local_atom_files"]))
    for filename in result.files:
        try:
            result.templates.extend(load_local_method_atom_file(filename))
        except (OSError, ValueError, TypeError, SyntaxError, json.JSONDecodeError) as exc:
            message = str(exc)
            if filename not in message:
                message = f"{filename}: {message}"
            result.errors.append(message)
    return result
