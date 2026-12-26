"""Package importer: imports .fnirsflow.zip packages."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fnirs_flow.execution.group_inputs import relink_participants
from fnirs_flow.exporters.package_policy import ABSOLUTE_MAX_PACKAGE_BYTES, is_safe_member_path, validate_archive_size
from fnirs_flow.infrastructure.concurrency import try_open_file_lock
from fnirs_flow.infrastructure.filesystem import (
    macos_metadata_ignore,
    remove_macos_metadata_paths,
)
from fnirs_flow.infrastructure.portability import (
    find_archive_absolute_path_records,
    format_archive_portability_error,
)
from fnirs_flow.infrastructure.scientific_paths import (
    SCIENTIFIC_RECEIPTS,
    compact_scientific_paths,
    remap_scientific_references,
)
from fnirs_flow.infrastructure.uri import ProjectURI, URIBindingStore, create_external_data_uri


def _validate_json_members(zf: zipfile.ZipFile, *, max_bytes: int = 1024**2) -> None:
    """Reject malformed JSON members before anything is written to disk."""
    for info in zf.infolist():
        name = info.filename
        if not name.lower().endswith(".json") or info.file_size > max_bytes:
            continue
        try:
            json.loads(zf.read(info))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"Package member {name} is not valid JSON: {exc}") from exc


def _atom_record_identity(atom: dict[str, Any]) -> str:
    return str(
        atom.get("atom_id")
        or atom.get("id")
        or atom.get("step_id")
        or atom.get("operation")
        or atom.get("atom_type")
        or ""
    )


def _quarantine_imported_atoms(extract_dir: Path, metadata: dict[str, Any]) -> set[str]:
    """Mark custom atoms from every package index, not just plan.json.

    Flow/DAG/atom-manifest files may carry atoms that never appear in the plan;
    leaving them untagged would let the execution security gate accept them.
    """
    from fnirs_flow.execution.operations import create_default_registry

    registry = None
    quarantined: set[str] = set()

    def classify(atom: dict[str, Any]) -> tuple[str, bool]:
        nonlocal registry
        operation = str(atom.get("operation") or atom.get("atom_type") or "")
        trust_level = str(atom.get("execution_trust_level", ""))
        origin = str(atom.get("origin", ""))
        is_custom = trust_level in {"project_custom", "imported_custom"} or origin in {
            "imported",
            "user_created",
        }
        if operation and not is_custom:
            registry = registry or create_default_registry()
            is_custom = not registry.has(operation)
        return _atom_record_identity(atom), is_custom

    # A later index can identify a custom operation whose earlier entry looks
    # built in. Resolve all identities before publishing any quarantine status.
    documents = []
    for filename, keys in (
        ("plan.json", ("method_atoms", "preprocessing_atoms", "analysis_atoms", "output_atoms")),
        ("flow.json", ("flow_atoms", "nodes")),
        ("execution_dag.json", ("atoms", "nodes")),
        ("method_atom_manifest.json", ("atoms",)),
    ):
        path = extract_dir / filename
        if not path.exists():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        records = [atom for key in keys for atom in payload.get(key) or [] if isinstance(atom, dict)]
        for atom in records:
            identity, custom = classify(atom)
            if custom and identity:
                quarantined.add(identity)
        documents.append((path, payload, records))

    for path, payload, records in documents:
        changed = False
        for atom in records:
            if _atom_record_identity(atom) in quarantined and atom.get("security_status") != "quarantined":
                atom["security_status"] = "quarantined"
                changed = True
        if changed:
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    metadata["quarantined_atoms"] = sorted(quarantined)
    return quarantined


def _plan_atom_records(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every Atom record, including compatibility category chains."""
    records: list[dict[str, Any]] = []
    seen_objects: set[int] = set()
    for key in ("method_atoms", "preprocessing_atoms", "analysis_atoms", "output_atoms"):
        for atom in plan.get(key) or []:
            if isinstance(atom, dict) and id(atom) not in seen_objects:
                records.append(atom)
                seen_objects.add(id(atom))
    return records


def _relative_data_path(value: str, old_root: Path | None = None) -> str:
    if not value:
        return ""
    if value.startswith("external-data://"):
        try:
            return ProjectURI(value).path.as_posix()
        except ValueError:
            return ""
    path = Path(value)
    if path.is_absolute():
        if old_root is None:
            return ""
        try:
            return path.relative_to(old_root).as_posix()
        except ValueError:
            return ""
    return path.as_posix()


def _local_input(root: Path, relative: str) -> Path:
    path = root / relative
    if not path.resolve().is_relative_to(root):
        raise ValueError(f"Package input resolves outside the data root: {relative}")
    return path


def _relink_manifest(manifest: dict[str, Any], data_root: Path) -> dict[str, Any]:
    """Bind portable data URIs to a local root without replacing stable identifiers."""
    root = data_root.resolve()
    if not root.is_dir():
        raise ValueError(f"Data root does not exist or is not a directory: {root}")
    old_root_text = str(manifest.get("local_root", ""))
    old_root = Path(old_root_text) if old_root_text else None
    dataset_id = str(manifest.get("dataset_id") or "dataset")
    missing_paths = []
    hash_mismatches = []
    if manifest.get("data_branch") == "vendor_processed_hb":
        for run in manifest.get("runs", []):
            dataset_id = str(manifest.get("dataset_id") or "vendor-processed-hb")
            run.pop("runtime_signal_path", None)
            for uri_field, hash_field in (
                ("signal_uri", "input_sha256"),
                ("artifact_mask_uri", "artifact_mask_sha256"),
            ):
                uri = str(run.get(uri_field, ""))
                if not uri and uri_field == "artifact_mask_uri":
                    continue
                expected = str(run.get(hash_field) or "")
                relative_text = _relative_data_path(uri, old_root)
                # A flattened legacy export is safe to rebind only if the
                # original digest can identify the participant's file.
                if not relative_text and expected and Path(uri).is_absolute():
                    relative_text = Path(uri).name
                relative_text = create_external_data_uri(dataset_id, relative_text).path.as_posix()
                local_path = _local_input(root, relative_text)
                if not local_path.is_file() and expected:
                    basename_candidate = _local_input(root, Path(relative_text).name)
                    if basename_candidate.is_file():
                        local_path = basename_candidate
                        relative_text = Path(relative_text).name
                run[uri_field] = str(create_external_data_uri(dataset_id, relative_text))
                if not local_path.is_file():
                    missing_paths.append(str(local_path))
                    continue
                actual = _hash_package(local_path)
                if expected and actual != expected:
                    hash_mismatches.append(
                        {
                            "fnirs_record_id": str(run.get("fnirs_record_id", "")),
                            "artifact": uri_field,
                            "path": str(local_path),
                            "expected_sha256": expected,
                            "actual_sha256": actual,
                        }
                    )
        if hash_mismatches:
            ids = [item["fnirs_record_id"] for item in hash_mismatches]
            raise ValueError(f"Processed-Hb input SHA-256 mismatch for records: {ids}")
    for run in manifest.get("subject_session_runs", []):
        relative_text = str(run.get("relative_path", ""))
        if not relative_text:
            relative_text = _relative_data_path(str(run.get("uri") or run.get("path", "")), old_root)
        portable_run = create_external_data_uri(dataset_id, relative_text)
        relative_text = portable_run.path.as_posix()
        run_path = _local_input(root, relative_text)
        run_uri = str(portable_run)
        run["relative_path"] = relative_text
        run["path"] = run_uri
        run["uri"] = run_uri
        if not run_path.is_file():
            missing_paths.append(str(run_path))
        elif run.get("size_bytes") and run_path.stat().st_size != run["size_bytes"]:
            raise ValueError(f"Package input size mismatch: {relative_text}")

        events_text = str(run.get("events_uri") or run.get("events_path") or "")
        events_relative = _relative_data_path(events_text, old_root)
        if events_text and not events_relative:
            raise ValueError(f"Invalid package events reference for {relative_text}")
        if not events_relative and relative_text.endswith("_nirs.snirf"):
            events_relative = relative_text.removesuffix("_nirs.snirf") + "_events.tsv"
        if events_relative:
            portable_events = create_external_data_uri(dataset_id, events_relative)
            events_path = _local_input(root, portable_events.path.as_posix())
            events_uri = str(portable_events)
            run["events_path"] = events_uri if events_path.is_file() else ""
            if events_text and not events_path.is_file():
                missing_paths.append(str(events_path))
            run["events_uri"] = events_uri if events_text or events_path.is_file() else ""

    for item in manifest.get("files", []):
        relative = _relative_data_path(str(item.get("uri") or item.get("path", "")), old_root)
        if relative:
            uri = str(create_external_data_uri(dataset_id, relative))
            item["path"] = uri
            item["uri"] = uri

    for table in manifest.get("metadata_tables", []):
        relative = _relative_data_path(str(table.get("uri") or table.get("path", "")), old_root)
        if relative:
            uri = str(create_external_data_uri(dataset_id, relative))
            table["path"] = uri
            table["uri"] = uri

    manifest["dataset_id"] = dataset_id
    manifest["local_root"] = ""
    manifest["external_data_uri_prefix"] = f"external-data://{dataset_id}/"
    manifest["requires_data_binding"] = bool(missing_paths)
    return {"data_root": str(root), "missing_paths": missing_paths, "hash_mismatches": hash_mismatches}


def _write_uri_binding(package_dir: Path, dataset_id: str, data_root: Path) -> None:
    """Persist a local-only binding for imported package reruns."""
    URIBindingStore(package_dir).bind(dataset_id, data_root)


def relink_package_data(
    package_dir: str | Path,
    data_root: str | Path,
    *,
    persist_binding: bool = True,
) -> dict[str, Any]:
    """Relink an imported package in root or project/compiled layout."""
    package_dir = Path(package_dir)
    manifest_path = package_dir / "data_manifest.json"
    if not manifest_path.exists():
        manifest_path = package_dir / "compiled" / "data_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"data_manifest.json not found in {package_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    result = _relink_manifest(manifest, Path(data_root))
    if result["missing_paths"]:
        return {**result, "manifest_path": str(manifest_path)}
    relink_participants(manifest_path.parent, manifest, Path(data_root))
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if persist_binding:
        _write_uri_binding(package_dir, str(manifest.get("dataset_id") or "dataset"), Path(data_root))
    metadata_path = package_dir / "import_metadata.json"
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["relinked"] = True
        metadata["dataset_id"] = str(manifest.get("dataset_id") or "dataset")
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {**result, "manifest_path": str(manifest_path)}


def _validate_zip_path(member: str, outdir: Path, *, destination: str | None = None) -> bool:
    """Check that a zip member path doesn't escape the output directory."""
    try:
        if not is_safe_member_path(member):
            return False
        target = (outdir / (destination or member)).resolve()
        return target.is_relative_to(outdir.resolve())
    except (ValueError, OSError):
        return False


def _hash_zip_member(zf: zipfile.ZipFile, member: str) -> str:
    digest = hashlib.sha256()
    with zf.open(member) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_package(package_path: Path) -> str:
    digest = hashlib.sha256()
    with package_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_declared_manifest(zf: zipfile.ZipFile, names: set[str], manifest: dict[str, Any] | None) -> None:
    if manifest is None:
        return
    declared = manifest.get("files", {})
    if not isinstance(declared, dict):
        raise ValueError("manifest.json files field must be an object")
    for member, details in declared.items():
        if member == "manifest.json":
            continue
        if member not in names:
            raise ValueError(f"Manifest declares missing file: {member}")
        if not isinstance(details, dict):
            raise ValueError(f"Manifest entry for {member} must be an object")
        expected = str(details.get("sha256", ""))
        if expected and _hash_zip_member(zf, member) != expected:
            raise ValueError(f"Checksum mismatch for {member}")


def _validate_zip_for_import(
    package_path: Path, zf: zipfile.ZipFile, extract_dir: Path, *, allow_large_package: bool,
) -> tuple[list[zipfile.ZipInfo], dict[str, str]]:
    manifest = validate_archive_size(zf, package_path.stat().st_size, allow_large_package=allow_large_package)
    infos = zf.infolist()
    names = [info.filename for info in infos]
    # Derive extraction names locally. Never use a supplied manifest as a destination map.
    aliases = compact_scientific_paths(names)
    file_infos: list[zipfile.ZipInfo] = []
    for info in infos:
        member = info.filename
        if not _validate_zip_path(member, extract_dir, destination=aliases.get(member)):
            raise ValueError(f"Unsafe zip entry: {member}")
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError(f"Symbolic links are not allowed in packages: {member}")
        if not info.is_dir():
            file_infos.append(info)

    path_findings = find_archive_absolute_path_records(zf)
    if path_findings:
        raise ValueError(format_archive_portability_error(path_findings))

    _verify_declared_manifest(zf, {info.filename for info in file_infos}, manifest)
    return file_infos, aliases


def _update_legacy_receipts(root: Path, extracted: list[str], aliases: dict[str, str]) -> None:
    """Keep original scientific bytes and update only the staged receipts and their index."""
    changed = {}
    for name in (SCIENTIFIC_RECEIPTS | {"history/attempts.jsonl"}).intersection(extracted):
        path = root / name
        text = path.read_text(encoding="utf-8")
        history = name.endswith(".jsonl")
        original = [json.loads(line) for line in text.splitlines() if line.strip()] if history else json.loads(text)
        updated = remap_scientific_references(original, aliases)
        if original == updated:
            continue
        if history:
            content = "".join(json.dumps(item, sort_keys=True) + "\n" for item in updated)
        else:
            content = json.dumps(updated, indent=2)
        data = content.encode("utf-8")
        path.write_bytes(data)
        changed[name] = hashlib.sha256(data).hexdigest()
    if "manifest.json" in extracted:
        manifest_path = root / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        files = manifest.get("files", {})
        for name, digest in changed.items():
            if name in files:
                files[name]["sha256"] = digest
        manifest["files"] = {aliases.get(name, name): entry for name, entry in files.items()}
        manifest["scientific_paths"] = aliases
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _extract_validated_members(
    zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], extract_dir: Path, aliases: dict[str, str],
) -> list[str]:
    extracted: list[str] = []
    for info in infos:
        name = aliases.get(info.filename, info.filename)
        target = (extract_dir / name).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as source, target.open("wb") as destination:
            shutil.copyfileobj(source, destination)
        extracted.append(name)
    if aliases:
        _update_legacy_receipts(extract_dir, extracted, aliases)
    return extracted


def import_package(
    package_path: str | Path,
    outdir: str | Path,
    relink_data: bool = False,
    data_root: str | Path | None = None,
    project_layout: bool = False,
    persist_binding: bool = True,
    *,
    allow_large_package: bool = False,
) -> dict[str, Any]:
    """Validate a portable package in a staging directory before publication."""
    target = Path(outdir)
    target.parent.mkdir(parents=True, exist_ok=True)
    package_path = Path(package_path)
    lease = try_open_file_lock(target.parent / f".{target.name}.import.lease")
    if lease is None:
        raise ValueError("Another import is already updating the destination")
    with lease, TemporaryDirectory(dir=target.parent, prefix=f".{target.name}.import-") as directory:
        staging = Path(directory) / "output"
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise ValueError("The import destination must be a directory")
        incoming = Path(directory) / "incoming"
        result = _import_package_into(
            package_path, incoming, relink_data, data_root, project_layout, persist_binding,
            allow_large_package=allow_large_package,
        )
        # Never merge a second package with managed results of a prior import.
        # A standalone import has no revision history, so keep its old tree
        # outside the export root and return the backup path to the caller.
        replace_output = any((target / name).exists() for name in (
            "import_metadata.json", "derivatives", "compiled", "logs", "flow.json",
        ))
        if target.exists():
            for path in incoming.rglob("*"):
                relative = path.relative_to(incoming)
                if any((target / part).is_symlink() for part in (relative, *relative.parents)):
                    raise ValueError(f"Package member conflicts with an existing symlink: {relative}")
        if target.exists() and not replace_output:
            shutil.copytree(target, staging, symlinks=True, ignore=macos_metadata_ignore)
            shutil.copytree(incoming, staging, dirs_exist_ok=True)
        else:
            incoming.rename(staging)
        previous = target.parent / f".{target.name}.previous-{uuid.uuid4().hex}"
        had_previous = target.exists()
        if had_previous:
            os.replace(target, previous)
        try:
            os.replace(staging, target)
        except BaseException:
            if had_previous:
                os.replace(previous, target)
            raise
        if had_previous and replace_output:
            result["previous_output_dir"] = str(previous)
        elif had_previous:
            shutil.rmtree(previous, ignore_errors=True)

    result["output_dir"] = str(target)
    result["compiled_dir"] = str(target / "compiled" if project_layout else target)
    return result


def _import_package_into(
    package_path: Path,
    outdir: Path,
    relink_data: bool,
    data_root: str | Path | None,
    project_layout: bool,
    persist_binding: bool,
    *,
    allow_large_package: bool,
) -> dict[str, Any]:
    """Import into a private staging workspace.

    Args:
        package_path: Path to the .fnirsflow.zip file
        outdir: Directory to extract contents to
        relink_data: Whether to relink data paths
        data_root: New data root path for relinking

    Returns:
        Dict with import results
    """
    package_path = Path(package_path)
    if package_path.stat().st_size > ABSOLUTE_MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds the absolute limit of 8 GiB")
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    extract_dir = outdir / "compiled" if project_layout else outdir

    extract_dir.mkdir(parents=True, exist_ok=True)

    extracted_files: list[str] = []

    with zipfile.ZipFile(package_path, "r") as zf:
        file_infos, aliases = _validate_zip_for_import(
            package_path, zf, extract_dir, allow_large_package=allow_large_package,
        )
        _validate_json_members(zf)
        extracted_files = _extract_validated_members(zf, file_infos, extract_dir, aliases)

    manifest_path = extract_dir / "data_manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest_path.exists()
        else {"dataset_id": "dataset"}
    )

    # Relink data if requested
    relinked = False
    if relink_data and data_root is not None:
        if manifest_path.exists():
            binding = _relink_manifest(manifest, Path(data_root))
            if binding["missing_paths"]:
                raise ValueError(f"Missing package input: {binding['missing_paths'][0]}")
            relink_participants(extract_dir, manifest, Path(data_root))
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            if persist_binding:
                _write_uri_binding(outdir, str(manifest.get("dataset_id") or "dataset"), Path(data_root))
            relinked = True

    # Mark imported flow as read-only and quarantine custom atoms
    import_metadata: dict[str, Any] = {
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "source_package": package_path.name,
        "source_package_sha256": _hash_package(package_path),
        "read_only": True,
        "quarantined_atoms": [],
        "relinked": relinked,
        "dataset_id": str(manifest.get("dataset_id") or "dataset"),
    }
    # Keep the original execution as package evidence, never as a new local job.
    if "action_attempt.json" in extracted_files:
        attempt = json.loads((extract_dir / "action_attempt.json").read_text(encoding="utf-8"))
        if isinstance(attempt, dict) and isinstance(attempt.get("result"), dict):
            run_id = attempt.get("attempt_id")
            result = attempt["result"]
            if isinstance(run_id, str) and run_id and result.get("attempt_id") == run_id:
                records = result.get("runs")
                if not isinstance(records, list):
                    records = []
                import_metadata["execution"] = {
                    "run_id": run_id,
                    "snapshot_id": str(attempt.get("snapshot_id") or result.get("snapshot_id") or ""),
                    "record_ids": [r["run_id"] for r in records
                                   if isinstance(r, dict) and isinstance(r.get("run_id"), str)],
                }
    import_metadata["has_results"] = any(
        path.startswith("derivatives/") or path.endswith("qc_summary.json") for path in extracted_files
    )

    # Check custom atoms in every package index and quarantine them.
    _quarantine_imported_atoms(extract_dir, import_metadata)

    # Write import metadata
    metadata_path = outdir / "import_metadata.json"
    metadata_path.write_text(json.dumps(import_metadata, indent=2), encoding="utf-8")
    remove_macos_metadata_paths(outdir)

    return {
        "extracted_files": extracted_files,
        "relinked": relinked,
        "read_only": True,
        "quarantined_atoms": import_metadata["quarantined_atoms"],
        "package_path": str(package_path),
        "output_dir": str(outdir),
        "compiled_dir": str(extract_dir),
    }


def fork_package(
    package_dir: str | Path,
    fork_dir: str | Path,
    unfork: bool = False,
) -> dict[str, Any]:
    """Fork an imported package to a new editable directory.

    Args:
        package_dir: Directory containing the imported package
        fork_dir: New directory for the forked copy
        unfork: If True, remove the read-only editing restriction. Quarantine
            decisions remain intact and require explicit per-atom trust.

    Returns:
        Dict with fork results
    """
    import shutil

    package_dir = Path(package_dir)
    fork_dir = Path(fork_dir)

    if fork_dir.exists():
        raise ValueError(f"Fork directory already exists: {fork_dir}")

    # Copy the package without Finder/AppleDouble metadata sidecars.
    shutil.copytree(package_dir, fork_dir, ignore=macos_metadata_ignore)

    # Update import metadata
    metadata_path = fork_dir / "import_metadata.json"
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if unfork:
            metadata["read_only"] = False
            metadata["forked_at"] = datetime.now(timezone.utc).isoformat()
            # Forking makes the project editable but does not implicitly trust code.
            plan_path = fork_dir / "compiled" / "plan.json"
            if not plan_path.exists():
                plan_path = fork_dir / "plan.json"
            if plan_path.exists():
                plan = json.loads(plan_path.read_text(encoding="utf-8"))
                for atom in _plan_atom_records(plan):
                    if _atom_record_identity(atom) not in metadata.get("quarantined_atoms", []):
                        atom.pop("security_status", None)
                plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        else:
            metadata["forked_at"] = datetime.now(timezone.utc).isoformat()
            metadata["read_only"] = True
        metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    remove_macos_metadata_paths(fork_dir)

    return {
        "fork_dir": str(fork_dir),
        "read_only": not unfork,
        "unforked": unfork,
    }


def trust_atom(
    project_dir: str | Path,
    atom_id: str,
) -> dict[str, Any]:
    """Trust a quarantined atom, allowing it to execute.

    Args:
        project_dir: Directory containing the project
        atom_id: ID of the atom to trust

    Returns:
        Dict with trust result
    """
    project_dir = Path(project_dir)
    compiled_dir = project_dir / "compiled"
    if not compiled_dir.exists():
        compiled_dir = project_dir
    plan_path = compiled_dir / "plan.json"

    if not plan_path.exists():
        return {"error": "plan.json not found"}

    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    found = False
    trusted_at = datetime.now(timezone.utc).isoformat()

    for atom in _plan_atom_records(plan):
        if (atom.get("atom_id") or atom.get("id") or atom.get("step_id")) == atom_id:
            atom["security_status"] = "trusted"
            atom["trusted_at"] = trusted_at
            found = True

    if found:
        plan_path.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        flow_path = compiled_dir / "flow.json"
        if flow_path.exists():
            flow = json.loads(flow_path.read_text(encoding="utf-8"))
            for atom in flow.get("flow_atoms", flow.get("nodes", [])):
                if atom.get("id") == atom_id or atom.get("atom_id") == atom_id:
                    atom["security_status"] = "trusted"
                    atom.setdefault("metadata", {})["trusted_at"] = trusted_at
            flow_path.write_text(json.dumps(flow, indent=2), encoding="utf-8")
        dag_path = compiled_dir / "execution_dag.json"
        if dag_path.exists():
            dag = json.loads(dag_path.read_text(encoding="utf-8"))
            for atom in dag.get("atoms", dag.get("nodes", [])):
                if atom.get("atom_id") == atom_id or atom.get("step_id") == atom_id:
                    atom["security_status"] = "trusted"
                    atom["trusted_at"] = trusted_at
            dag_path.write_text(json.dumps(dag, indent=2), encoding="utf-8")
        manifest_path = compiled_dir / "method_atom_manifest.json"
        if manifest_path.exists():
            atom_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for atom in atom_manifest.get("atoms", []):
                if atom.get("atom_id") == atom_id:
                    atom["security_status"] = "trusted"
                    atom["trusted_at"] = trusted_at
            manifest_path.write_text(json.dumps(atom_manifest, indent=2), encoding="utf-8")
        metadata_path = project_dir / "import_metadata.json"
        if not metadata_path.exists():
            owner = project_dir.parent if project_dir.name == "compiled" else compiled_dir
            metadata_path = owner / "import_metadata.json"
        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            metadata["quarantined_atoms"] = [item for item in metadata.get("quarantined_atoms", []) if item != atom_id]
            metadata.setdefault("trust_decisions", []).append(
                {
                    "atom_id": atom_id,
                    "decision": "trusted",
                    "trusted_at": trusted_at,
                }
            )
            metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        return {"atom_id": atom_id, "status": "trusted", "trusted_at": trusted_at}
    else:
        return {"error": f"Atom not found: {atom_id}"}


def check_package_integrity(package_path: str | Path) -> dict[str, Any]:
    """Check package integrity and required files."""
    package_path = Path(package_path)
    issues: list[str] = []

    if not package_path.exists():
        return {"valid": False, "issues": ["Package file does not exist"], "file_count": 0}

    from fnirs_flow.exporters.package_verifier import verify_package

    result = verify_package(package_path)
    issues.extend(result.errors)
    issues.extend(f"Missing required file: {member}" for member in result.missing_files)
    issues.extend(f"Checksum mismatch: {member}" for member in result.checksum_mismatches)
    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            names = zf.namelist()
            if "execution_dag.json" not in names and "execution_dag.json" not in result.missing_files:
                issues.append("Missing required file: execution_dag.json")
    except (OSError, zipfile.BadZipFile):
        return {"valid": False, "issues": ["Corrupt zip file"], "file_count": 0}

    return {
        "valid": len(issues) == 0,
        "issues": issues,
        "file_count": len(names),
    }


def rerun_package(
    package_dir: str | Path,
    outdir: str | Path | None = None,
    participant_labels: list[str] | None = None,
    task_labels: list[str] | None = None,
    run_labels: list[str] | None = None,
    continue_on_failure: bool = True,
) -> dict[str, Any]:
    """Rerun an imported package after data relink.

    Validates that data_manifest.json can be resolved through either the legacy
    local_root field or a local uri_bindings.json entry, then triggers
    ExecutionService to re-execute the analysis pipeline.

    Args:
        package_dir: Directory containing the imported package
        outdir: Output directory for results (defaults to package_dir)
        participant_labels: Filter by participant labels
        task_labels: Filter by task labels
        run_labels: Filter by run labels
        continue_on_failure: Continue processing if one run fails

    Returns:
        Dict with rerun results including attempt_id, run counts, and report paths

    Raises:
        FileNotFoundError: If package_dir or required files don't exist
        ValueError: If data_manifest.json is missing or no valid data binding exists
    """
    from fnirs_flow.execution.service import ExecutionRequest, ExecutionService

    package_dir = Path(package_dir)
    outdir_path = Path(outdir) if outdir else package_dir

    plan_path = package_dir / "plan.json"
    if not plan_path.exists():
        raise FileNotFoundError(f"plan.json not found in {package_dir}")

    manifest_path = package_dir / "data_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"data_manifest.json not found in {package_dir}. "
            "Run import_package() with relink_data=True and data_root first."
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    local_root = str(manifest.get("local_root", "") or "")
    data_root = Path(local_root) if local_root else None
    if data_root is None or not data_root.exists():
        dataset_id = str(manifest.get("dataset_id") or "dataset")
        data_root = URIBindingStore(package_dir).get_binding(dataset_id)

    if data_root is None or not data_root.exists():
        raise ValueError(
            "data_manifest.json has no valid local_root or external-data binding. "
            "Relink data paths before rerunning."
        )

    # Check for quarantined atoms
    metadata_path = package_dir / "import_metadata.json"
    if package_dir.name == "compiled" and not metadata_path.exists():
        metadata_path = package_dir.parent / "import_metadata.json"
    quarantined: list[str] = []
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        quarantined = metadata.get("quarantined_atoms", [])
        if quarantined:
            raise ValueError(
                f"Package has quarantined atoms: {quarantined}. "
                "Review and trust each one via trust_atom() before rerunning."
            )

    if manifest.get("data_branch") == "vendor_processed_hb":
        from fnirs_flow.execution.processed_hb_pipeline import run_processed_hb

        if task_labels or run_labels:
            raise ValueError("Processed-Hb does not support task or run labels. Use participant labels.")
        processed = run_processed_hb(
            package_dir, outdir_path, data_root=data_root, participant_labels=participant_labels,
        )
        return {
            "attempt_id": "processed-hb-rerun",
            **{key: processed[key] for key in (
                "total_runs", "successful_runs", "failed_runs", "skipped_runs", "failure_ids",
            )},
            "reports": list(processed["artifacts"].values()),
            "outdir": str(outdir_path),
        }

    # Execute via ExecutionService
    service = ExecutionService()
    request = ExecutionRequest(
        project_dir=str(package_dir),
        outdir=str(outdir_path),
        participant_labels=participant_labels or [],
        task_labels=task_labels or [],
        run_labels=run_labels or [],
        data_root=str(data_root),
        continue_on_failure=continue_on_failure,
    )
    result = service.execute(request)

    return {
        "attempt_id": result.attempt_id,
        "total_runs": result.total_runs,
        "successful_runs": result.successful_runs,
        "failed_runs": result.failed_runs,
        "skipped_runs": result.skipped_runs,
        "reports": result.reports,
        "failure_ids": result.failure_ids,
        "outdir": str(outdir_path),
    }
