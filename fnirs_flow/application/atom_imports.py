"""Validate local MethodAtom declarations and install each file as one JSON batch."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any, BinaryIO
from uuid import uuid4

from fnirs_flow.application.models import AtomImportItem, AtomImportRequest, AtomSource
from fnirs_flow.execution.operations import OperationSpec, create_default_registry
from fnirs_flow.flow.atoms import MethodAtomOrigin
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.infrastructure.concurrency import try_open_file_lock
from fnirs_flow.registry import atom_templates
from fnirs_flow.registry.local_atoms import parse_local_method_atoms
from fnirs_flow.registry.node_library import MethodAtomLibrary, MethodAtomTemplate
from fnirs_flow.registry.python_atoms import (
    SOURCE_KEY,
    fingerprint,
    inspect_python_atom,
    read_python_atom,
    registration_path,
    source_path,
)


class AtomConflict(ValueError):
    """The supplied definition would shadow another installed template or handler."""


def managed_preset_path(template: MethodAtomTemplate) -> Path | None:
    """Only declaration batches created by the WebUI are editable as JSON."""
    if (template.origin != MethodAtomOrigin.IMPORTED or template.metadata.get(SOURCE_KEY)
            or template.implementation_module or template.implementation_callable):
        return None
    path = Path(template.metadata.get("local_atom_file", ""))
    if (path.parent == atom_templates.settings.local_atom_dir.expanduser()
            and re.fullmatch(r"(?:atoms|webui)-[0-9a-f]{32}\.json", path.name)
            and not path.is_symlink()):
        return path
    return None


# The catalog is process-wide. Queue local writers before starting the
# cross-process inactivity timeout, including writers editing saved presets.
_writer_lock = Lock()


def _import_lock(directory: Path, *, timeout: float = 1.5) -> BinaryIO:
    """Allow progress by other processes, but bound waits even under continual churn."""
    stop = time.monotonic() + 30.0
    deadline = stop
    last_change = None
    while True:
        lease = try_open_file_lock(directory / ".import.lock")
        if lease is not None:
            return lease
        # Atomic replacements and removals update the directory, even on
        # systems where another writer reacquires the lease between polls.
        changed = directory.stat().st_mtime_ns
        now = time.monotonic()
        if changed != last_change:
            deadline = min(stop, now + timeout)
            last_change = changed
        remaining = deadline - now
        if remaining <= 0:
            raise AtomConflict("Another Atom import or edit is in progress. Retry in a moment.")
        time.sleep(min(0.02, remaining))


def _validate_template(template: MethodAtomTemplate) -> None:
    identifier = template.template_id
    if not identifier.strip() or identifier != identifier.strip() or any(c in identifier for c in "/\\"):
        raise ValueError("Use a non-empty template_id without surrounding spaces or path separators.")
    if not template.name.strip() or not template.atom_type.strip() or (
        template.operation is not None and not template.operation.strip()
    ):
        raise ValueError(f"{identifier} needs a name, atom_type and a non-empty operation when supplied.")
    seen = set()
    for port in template.ports:
        if not port.name.strip() or not port.port_schema.strip():
            raise ValueError(f"{identifier} has a port without a name or schema.")
        key = (port.direction, port.name)
        if key in seen:
            raise ValueError(f"{identifier} repeats the {port.direction} port {port.name!r}.")
        seen.add(key)
    module, function = template.implementation_module, template.implementation_callable
    if module is not None or function is not None:
        if not module or not all(item.isidentifier() for item in module.split(".")) or not (
            function and function.isidentifier()
        ):
            raise ValueError(f"{identifier} needs implementation in module:callable format.")
    if not isinstance(template.metadata.get("evidence_conditions", {}), dict):
        raise ValueError(f"{identifier} needs an object for evidence_conditions.")


def _checked_record(template: MethodAtomTemplate, spec: OperationSpec | None) -> dict[str, Any]:
    """Validate a new or edited definition without changing any saved Flow."""
    if template.backend_binding and not template.implementation_module and not template.metadata.get(SOURCE_KEY):
        if not spec or not spec.handler_factory_for(template.backend_binding.backend_id):
            raise ValueError("The backend binding requires a registered executable operation.")
    for key in ("local_atom_file", "local_atom_format", "merged_template_ids", "merged_template_variants",
                "operation_group"):
        template.metadata.pop(key, None)
    check = MethodAtomLibrary()
    check.register(template)
    check.create_atom(template.template_id, atom_id="preview")
    return template.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=True)


def _batch_bytes(declarations: list[dict[str, Any]]) -> bytes:
    content = json.dumps({"templates": declarations}, ensure_ascii=False, indent=2, allow_nan=False)
    return content.encode("utf-8")


def _prepare(
    templates: list[MethodAtomTemplate], request: AtomImportRequest,
) -> tuple[list[AtomImportItem], bytes]:
    library = atom_templates.create_method_atom_library()
    registry = create_default_registry()
    operations: dict[str, bool] = {}
    items = []
    declarations = []
    for template in templates:
        _validate_template(template)
        identifier = template.template_id
        operation = template.operation or template.atom_type
        current = library.get(identifier)
        if request.editing_id is not None:
            if request.editing_id != identifier or not current or not current.metadata.get(SOURCE_KEY):
                raise AtomConflict("Keep the original template_id when editing a registered Python Atom.")
            if current.metadata[SOURCE_KEY] != request.previous_sha256:
                raise AtomConflict("This Atom changed in another editor. Export your draft and reopen the latest code.")
            if current.operation != operation:
                raise AtomConflict("Keep the original operation when editing, or register a new Atom.")
        elif current is not None:
            raise AtomConflict(f"Template ID {identifier!r} already exists. Choose a different template_id.")
        spec = registry.get(operation)
        has_handler = operations.get(operation, bool(spec and spec.execution_route != "literature_candidate"))
        implementation = None
        if template.implementation_module:
            if (spec is not None and current is None) or operation in operations:
                raise AtomConflict(f"Operation {operation!r} already exists. Use a unique operation for new code.")
            implementation = f"{template.implementation_module}:{template.implementation_callable}"
        operations[operation] = has_handler or implementation is not None
        if current is None:
            library.register(template)
        declarations.append(_checked_record(template, spec))
        items.append(AtomImportItem(
            template_id=identifier, name=template.name, category=template.category.value, operation=operation,
            inputs=[f"{p.name} ({p.port_schema})" for p in template.input_ports],
            outputs=[f"{p.name} ({p.port_schema})" for p in template.output_ports],
            default_config=template.default_config, implementation=implementation, registered_operation=has_handler,
            python_source_sha256=template.metadata.get(SOURCE_KEY),
        ))
    return items, _batch_bytes(declarations)


def parse_upload(request: AtomImportRequest) -> tuple[list[MethodAtomTemplate], str | None]:
    suffix = Path(request.filename).suffix.lower()
    if suffix not in {".json", ".py"} or (request.python_source and suffix != ".py"):
        raise ValueError("Choose a JSON or Python Atom declaration (.json or .py).")
    content = request.content.lstrip("\ufeff")
    if suffix == ".py" and len(content) > 1_000_000:
        raise ValueError("Python Atom files may contain up to 1,000,000 characters.")
    templates = parse_local_method_atoms(Path("atom" + suffix), content)
    if not templates:
        raise ValueError("No Atom declarations found in this file.")
    for template in templates:
        template.metadata.pop(SOURCE_KEY, None)
    python = suffix == ".py" and inspect_python_atom(content, templates, required=request.python_source)
    if request.editing_id is not None or request.previous_sha256 is not None:
        if not python or not request.editing_id or not request.previous_sha256:
            raise ValueError("Editing requires the original Python template ID and version.")
    return templates, content if python else None


def _publish(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(content)
            stream.close()
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)


def import_atom_declarations(request: AtomImportRequest) -> list[AtomImportItem]:
    """Publish the registry entry only after its immutable source is available."""
    templates, python = parse_upload(request)
    if request.preview:
        return _prepare(templates, request)[0]
    directory = atom_templates.settings.local_atom_dir.expanduser()
    with _writer_lock, _import_lock(directory):
        items, content = _prepare(templates, request)
        if python is not None:
            target = registration_path(directory, templates[0].template_id)
            if request.editing_id is not None:
                # Compare against the actual file under the lock, even on coarse-mtime filesystems.
                try:
                    (saved,) = json.loads(target.read_bytes())["templates"]
                    version = saved["metadata"][SOURCE_KEY]
                    identifier = saved["template_id"]
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise AtomConflict("The registered code changed. Reload before saving.") from exc
                if version != request.previous_sha256 or identifier != request.editing_id:
                    raise AtomConflict("The registered code changed. Reload before saving.")
            elif target.exists():
                raise AtomConflict("This Python Atom is already registered.")
            _publish(source_path(directory, fingerprint(python)), python.encode("utf-8"))
        else:
            target = directory / f"atoms-{uuid4().hex}.json"
        _publish(target, content)
        return items


def _preset_record(template_id: str) -> tuple[Path, list[dict[str, Any]], int, str]:
    template = atom_templates.create_method_atom_library().get(template_id)
    source = managed_preset_path(template) if template else None
    if not source:
        raise FileNotFoundError(template_id)
    batch = json.loads(source.read_text(encoding="utf-8-sig"))
    records = batch.get("templates") if isinstance(batch, dict) else None
    if not isinstance(records, list) or not all(isinstance(item, dict) for item in records):
        raise ValueError("Expected a saved Atom batch.")
    matches = [i for i, item in enumerate(records) if item.get("template_id") == template_id]
    if not matches:
        raise FileNotFoundError(template_id)
    if len(matches) != 1:
        raise AtomConflict("The template ID is ambiguous in its saved batch.")
    index = matches[0]
    # Include the installation ID, but exclude siblings so their edits remain independent.
    version = canonical_json_sha256({"file": source.name, "declaration": records[index]})
    return source, records, index, version


def read_preset(template_id: str) -> tuple[dict[str, Any], str]:
    _, records, index, version = _preset_record(template_id)
    return records[index], version


def change_preset(template_id: str, version: str, declaration: dict[str, Any] | None = None) -> None:
    """Replace or delete a single declaration under the same lock used by imports."""
    with _writer_lock, _import_lock(atom_templates.settings.local_atom_dir.expanduser()):
        source, records, index, current = _preset_record(template_id)
        if version != current:
            raise AtomConflict("This template changed. Reopen it in Atom Library before trying again.")
        if declaration is None:
            records.pop(index)
        else:
            if declaration.get("template_id") != template_id or "templates" in declaration:
                raise ValueError("Save one declaration with the original template ID.")
            template, = parse_local_method_atoms(Path("atom.json"), json.dumps(declaration, allow_nan=False))
            _validate_template(template)
            if template.implementation_module or template.metadata.get(SOURCE_KEY):
                raise ValueError("A JSON preset cannot replace a Python implementation.")
            spec = create_default_registry().get(template.operation or template.atom_type)
            records[index] = _checked_record(template, spec)
        if records:
            _publish(source, _batch_bytes(records))
        else:
            source.unlink()


def export_atom_source(template_id: str) -> AtomSource:
    """Return a single portable declaration or the exact managed Python file."""
    template = atom_templates.create_method_atom_library().get(template_id)
    if not template:
        raise LookupError("Atom not found.")
    stem = re.sub(r"[^a-zA-Z0-9_-]", "_", template_id)[:64]
    digest = template.metadata.get(SOURCE_KEY)
    if digest:
        content, _ = read_python_atom(
            atom_templates.settings.local_atom_dir.expanduser(), digest, template_id,
            template.operation or template.atom_type,
        )
        return AtomSource(filename=stem + ".py", content=content, sha256=digest)
    data = template.model_dump(mode="json", by_alias=True, exclude_defaults=True, exclude_none=True)
    for key in ("origin", "implementation_module", "implementation_callable"):
        data.pop(key, None)
    if template.implementation_module and template.implementation_callable:
        data["implementation"] = f"{template.implementation_module}:{template.implementation_callable}"
    for key in ("local_atom_file", "local_atom_format", "operation_group", "merged_template_ids",
                "merged_template_variants"):
        data.get("metadata", {}).pop(key, None)
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return AtomSource(filename=stem + ".json", content=content, sha256=fingerprint(content))
