"""Package exporter: creates .fnirsflow.zip packages with multiple profiles."""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import os
import zipfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

import fnirs_flow
from fnirs_flow.exporters.package_policy import (
    MAX_MEMBER_BYTES,
    MAX_PACKAGE_BYTES,
    SizePolicy,
    validate_archive_size,
)
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path, is_visible_data_file
from fnirs_flow.infrastructure.portability import (
    SIGNAL_OR_WORK_EXTENSIONS,
    TRACKABLE_EXTENSIONS,
    find_absolute_path_records,
    is_absolute_local_path,
)
from fnirs_flow.infrastructure.uri import ProjectURI, create_external_data_uri, create_project_uri


class PackageProfile(BaseModel):
    """Definition of a package export profile."""

    profile_id: str
    name: str
    description: str
    include_patterns: list[str] = Field(default_factory=list)
    include_reports: bool = True
    include_provenance: bool = False
    include_failure_manifest: bool = False


# Built-in package profiles
PACKAGE_PROFILES: dict[str, PackageProfile] = {
    "reproducibility_package": PackageProfile(
        profile_id="reproducibility_package",
        name="Reproducibility Package",
        description="Full package for reproducing analysis results",
        include_patterns=[
            "plan.json",
            "flow.json",
            "execution_dag.json",
            "method_atom_manifest.json",
            "adapter_manifest.json",
            "risk_register.json",
            "reporting_checklist.json",
            "artifact_manifest.json",
            "reproducibility_manifest.json",
            "data_manifest.json",
            "analysis_plan.md",
            "validation_report.md",
            "run_report.md",
            # §11: Dependency provenance files
            "dependency_plan.json",
            "environment_manifest.json",
            "backend_probe.json",
            "execution_summary.json",
            "dependency_installation_record.json",
            "parameter_confirmation_record.json",
            "analysis_manifest.json",
            "processed_hb_preset.json",
            "fnirs_re_channel_layout_mapping.csv",
            "run_manifest.csv",
            "event_ingestion_audit.csv",
            "design_matrix_manifest.csv",
            "input_provenance.csv",
            "channel_map.csv",
        ],
        include_reports=True,
        include_provenance=True,
        include_failure_manifest=True,
    ),
    "submission_package": PackageProfile(
        profile_id="submission_package",
        name="Submission Package",
        description="Lightweight package for journal submission",
        include_patterns=[
            "plan.json",
            "flow.json",
            "method_atom_manifest.json",
            "analysis_plan.md",
            "risk_register.json",
            "validation_report.md",
        ],
        include_reports=True,
        include_provenance=False,
        include_failure_manifest=False,
    ),
    "reviewer_package": PackageProfile(
        profile_id="reviewer_package",
        name="Reviewer Package",
        description="Comprehensive package for peer review",
        include_patterns=[
            "plan.json",
            "flow.json",
            "execution_dag.json",
            "method_atom_manifest.json",
            "adapter_manifest.json",
            "risk_register.json",
            "reporting_checklist.json",
            "artifact_manifest.json",
            "reproducibility_manifest.json",
            "data_manifest.json",
            "analysis_plan.md",
            "validation_report.md",
            "run_report.md",
            # §11: Dependency provenance files
            "dependency_plan.json",
            "environment_manifest.json",
            "backend_probe.json",
            "execution_summary.json",
            "parameter_confirmation_record.json",
        ],
        include_reports=True,
        include_provenance=True,
        include_failure_manifest=True,
    ),
}


def get_package_profile(profile_id: str) -> PackageProfile:
    """Get a package profile by ID. Raises ValueError if not found."""
    if profile_id not in PACKAGE_PROFILES:
        available = ", ".join(PACKAGE_PROFILES.keys())
        raise ValueError(f"Unsupported package profile: '{profile_id}'. Available: {available}")
    return PACKAGE_PROFILES[profile_id]


def list_package_profiles() -> list[PackageProfile]:
    """List all available package profiles."""
    return list(PACKAGE_PROFILES.values())


def _portable_relative_path(value: str, old_root: Path | None) -> str:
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


def _portable_data_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return a package-safe manifest with no machine-local data paths."""
    portable = cast(dict[str, Any], json.loads(json.dumps(manifest)))
    dataset_id = str(portable.get("dataset_id") or "dataset")
    old_root_text = str(portable.get("local_root", ""))
    old_root = Path(old_root_text) if old_root_text else None
    portable["local_root"] = ""
    portable["external_data_uri_prefix"] = f"external-data://{dataset_id}/"
    portable["requires_data_binding"] = True
    if portable.get("data_branch") == "vendor_processed_hb":
        frozen_uri_fields = {
            "signal_provenance_uri": "frozen_inputs/fnirs_signal_provenance.csv",
            "population_manifest_uri": "frozen_inputs/analysis_population_manifest.csv",
            "events_uri": "frozen_inputs/fnirs_events.tsv",
            "contrast_matrix_uri": "frozen_inputs/contrast_matrix.csv",
        }
        for field, relative in frozen_uri_fields.items():
            if portable.get(field):
                portable[field] = relative
        for run in portable.get("runs", []):
            run.pop("runtime_signal_path", None)
            for field in ("signal_uri", "artifact_mask_uri"):
                value = str(run.get(field, ""))
                if value and not value.startswith("external-data://"):
                    run[field] = str(create_external_data_uri("vendor-processed-hb", Path(value).name))
    access_instructions = str(portable.get("access_instructions", ""))
    if old_root_text and old_root_text in access_instructions:
        portable["access_instructions"] = (
            f"Bind external-data://{dataset_id}/ to a local dataset directory before rerunning."
        )

    for item in portable.get("files", []):
        relative = _portable_relative_path(str(item.get("uri") or item.get("path", "")), old_root)
        if relative:
            uri = str(create_external_data_uri(dataset_id, relative))
            item["path"] = uri
            item["uri"] = uri

    for run in portable.get("subject_session_runs", []):
        relative = str(run.get("relative_path", "")) or _portable_relative_path(
            str(run.get("uri") or run.get("path", "")), old_root
        )
        if relative:
            uri = str(create_external_data_uri(dataset_id, relative))
            run["relative_path"] = relative
            run["path"] = uri
            run["uri"] = uri

        events_relative = _portable_relative_path(str(run.get("events_uri") or run.get("events_path", "")), old_root)
        if events_relative:
            events_uri = str(create_external_data_uri(dataset_id, events_relative))
            run["events_path"] = events_uri
            run["events_uri"] = events_uri

    for table in portable.get("metadata_tables", []):
        relative = _portable_relative_path(str(table.get("uri") or table.get("path", "")), old_root)
        if relative:
            uri = str(create_external_data_uri(dataset_id, relative))
            table["path"] = uri
            table["uri"] = uri
    return portable


def _portable_project_json(value: Any, project_root: Path) -> Any:
    """Remove machine-local project paths from packaged JSON documents."""
    if isinstance(value, dict):
        portable: dict[str, Any] = {}
        for key, item in value.items():
            if key == "resolved_path":
                continue
            portable[key] = _portable_project_json(item, project_root)
        if portable.get("uri") and "path" in portable:
            portable["path"] = portable["uri"]
        elif portable.get("relative_path") and "path" in portable:
            portable["path"] = str(create_project_uri(f"outputs/{portable['relative_path']}"))
        return portable
    if isinstance(value, list):
        return [_portable_project_json(item, project_root) for item in value]
    if isinstance(value, str):
        path = Path(value)
        if path.is_absolute():
            try:
                relative = path.resolve().relative_to(project_root.resolve())
            except (OSError, ValueError):
                return path.name
            return str(create_project_uri(f"outputs/{relative.as_posix()}"))
    return value


def _local_basename(value: str) -> str:
    value = value.strip()
    if value.startswith("file://"):
        value = unquote(urlsplit(value).path)
    basename = value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return basename if basename not in {"", ".", ".."} else "local-path"


def portable_tabular_bytes(source: Path, project_root: Path) -> tuple[bytes, list[dict]]:
    """Rewrite local path cells without changing headers or quoted/multiline values.

    Legacy provenance fields are handled first; rewrite records contain hashes
    and basenames only, never the original machine-local path.
    """
    delimiter = "\t" if source.suffix.lower() == ".tsv" else ","
    root = project_root.resolve()
    rewrites: list[dict] = []
    output = io.StringIO(newline="")
    original_limit = csv.field_size_limit()
    csv.field_size_limit(max(original_limit, 10 * 1024**2))
    try:
        with source.open(newline="", encoding="utf-8-sig") as stream:
            first_line = stream.readline()
            stream.seek(0)
            newline = "\r\n" if first_line.endswith("\r\n") else "\r" if first_line.endswith("\r") else "\n"
            reader = csv.reader(stream, delimiter=delimiter)
            writer = csv.writer(output, delimiter=delimiter, lineterminator=newline)
            header = next(reader, None)
            if header is None:
                return b"", []
            writer.writerow(header)
            legacy = source.name in {"input_provenance.csv", "run_manifest.csv", "input_manifest.csv"}
            for row in reader:
                for index, original in enumerate(row):
                    column = header[index] if index < len(header) else f"column {index + 1}"
                    value = original
                    if legacy and column == "local_path":
                        value = ""
                    elif (
                        (
                            (source.name == "input_provenance.csv" and column == "input_uri")
                            or (source.name == "run_manifest.csv" and column == "fnirs_signal_uri")
                        )
                        and value
                        and not value.startswith(("project://", "external-data://"))
                    ):
                        value = str(create_external_data_uri("vendor-processed-hb", _local_basename(value)))
                    if value and not value.startswith(("project://", "external-data://")):
                        if is_absolute_local_path(value):
                            relative = None
                            if not value.strip().startswith("file://"):
                                path = Path(value.strip()).expanduser()
                                if path.is_absolute():
                                    try:
                                        relative = path.resolve().relative_to(root)
                                    except (OSError, ValueError):
                                        pass
                            value = (
                                str(create_project_uri("/".join(("outputs", *relative.parts))))
                                if relative is not None
                                else str(create_external_data_uri("local", _local_basename(value)))
                            )
                    if value != original:
                        row[index] = value
                        rewrites.append(
                            {
                                "column": column,
                                "original_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
                                "original_basename": _local_basename(original),
                                "replacement": value,
                            }
                        )
                writer.writerow(row)
    finally:
        csv.field_size_limit(original_limit)
    return output.getvalue().encode("utf-8"), rewrites


def export_package(
    outdir: str | Path,
    package_path: str | Path,
    profile_id: str = "reproducibility_package",
    exclude_raw_data: bool = True,
    *,
    max_package_bytes: int | None = None,
    max_member_bytes: int | None = None,
    exclude_members: Sequence[str] = (),
    selected_snapshot: Mapping[str, Any] | None = None,
    selected_attempt: Mapping[str, Any] | None = None,
    snapshot_history: Sequence[Mapping[str, Any]] = (),
    attempt_history: Sequence[Mapping[str, Any]] = (),
) -> Path:
    """Export a .fnirsflow.zip package.

    Args:
        outdir: Directory containing compiled outputs
        package_path: Output path for the .zip file
        profile_id: Package profile to use (default: reproducibility_package)
        exclude_raw_data: Always True for v1
        max_package_bytes: Compressed and extracted size limit (default: 10 MiB)
        max_member_bytes: Per-member extracted size limit (default: 8 MiB)
        exclude_members: Basenames or fnmatch patterns of members to omit and record
        selected_snapshot: Current or explicitly selected immutable design snapshot
        selected_attempt: Explicitly selected execution attempt metadata
        snapshot_history: Snapshot records included only for a history export
        attempt_history: Attempt records included only for a history export

    Returns:
        Path to the created package

    Raises:
        ValueError: If profile_id is not recognized
    """
    outdir = Path(outdir)
    package_path = Path(package_path)
    profile = get_package_profile(profile_id)
    size_limit = MAX_PACKAGE_BYTES if max_package_bytes is None else max_package_bytes
    size_policy = SizePolicy(
        max_package_bytes=size_limit,
        max_member_bytes=MAX_MEMBER_BYTES if max_member_bytes is None else max_member_bytes,
        max_uncompressed_bytes=size_limit,
    )
    excluded: dict[str, dict[str, Any]] = {}
    path_rewrites: list[dict] = []
    if not exclude_raw_data:
        raise ValueError("Raw signal data cannot be embedded in a .fnirsflow package")

    def is_excluded(arcname: str, size_bytes: int) -> bool:
        if any(
            fnmatch.fnmatchcase(arcname, pattern) or fnmatch.fnmatchcase(Path(arcname).name, pattern)
            for pattern in exclude_members
        ):
            excluded[arcname] = {"name": arcname, "size_bytes": size_bytes, "reason": "user_excluded"}
            return True
        return False

    def write_generated(zf: zipfile.ZipFile, arcname: str, content: str) -> None:
        if not is_excluded(arcname, len(content.encode("utf-8"))):
            zf.writestr(arcname, content)

    def add_portable_file(zf: zipfile.ZipFile, source: Path, arcname: str) -> None:
        if not source.is_file() or source.name.upper().endswith("_RE.TXT"):
            return
        # AppleDouble/resource-fork sidecars (``._name``) appear when a project
        # lives on a non-native volume (exFAT, SMB). They are binary metadata,
        # never project content, and must not be decoded or packaged.
        if is_macos_metadata_path(arcname):
            return
        if source.suffix.lower() in SIGNAL_OR_WORK_EXTENSIONS:
            return
        if source.suffix.lower() not in TRACKABLE_EXTENSIONS:
            return
        if is_excluded(arcname, source.stat().st_size):
            return
        if source.suffix.lower() in {".csv", ".tsv"}:
            try:
                content, rewrites = portable_tabular_bytes(source, outdir)
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"Package file is not UTF-8 text: {arcname}; re-encode it or exclude it with --exclude-name"
                ) from exc
            findings = find_absolute_path_records(source, content=content)
            if findings:
                raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
            zf.writestr(arcname, content)
            path_rewrites.extend({"member": arcname, **rewrite} for rewrite in rewrites)
            return
        if source.suffix.lower() == ".json":
            try:
                payload = json.loads(source.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
            else:
                if source.name == "data_manifest.json":
                    payload = _portable_data_manifest(payload)
                content = json.dumps(_portable_project_json(payload, outdir), indent=2).encode("utf-8")
                findings = find_absolute_path_records(source, content=content)
                if findings:
                    raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
                zf.writestr(arcname, content)
                return
        findings = find_absolute_path_records(source)
        if findings:
            raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
        zf.write(source, arcname)

    final_path = Path(package_path)
    working_path = final_path.with_name(f".{final_path.name}.tmp")
    working_path.unlink(missing_ok=True)
    package_path = working_path

    with zipfile.ZipFile(package_path, "w", zipfile.ZIP_DEFLATED) as zf:
        if selected_snapshot is not None:
            portable_snapshot = _portable_project_json(dict(selected_snapshot), outdir)
            write_generated(zf, "flow_snapshot.json", json.dumps(portable_snapshot, indent=2))
        if selected_attempt is not None:
            portable_attempt = _portable_project_json(dict(selected_attempt), outdir)
            write_generated(zf, "action_attempt.json", json.dumps(portable_attempt, indent=2))
        if snapshot_history:
            snapshot_lines = [
                json.dumps(_portable_project_json(dict(snapshot), outdir), sort_keys=True)
                for snapshot in snapshot_history
            ]
            write_generated(zf, "history/snapshots.jsonl", "\n".join(snapshot_lines) + "\n")
        if attempt_history:
            attempt_lines = [
                json.dumps(_portable_project_json(dict(attempt), outdir), sort_keys=True) for attempt in attempt_history
            ]
            write_generated(zf, "history/attempts.jsonl", "\n".join(attempt_lines) + "\n")

        # Add profile-specified files (check both root and compiled/ subdirectory)
        for pattern in profile.include_patterns:
            candidates = [
                outdir / pattern,
                outdir / "logs" / pattern,
                outdir / "compiled" / pattern,
            ]
            for candidate in candidates:
                if candidate.exists():
                    add_portable_file(zf, candidate, candidate.name)
                    break

        # Reproducibility and reviewer packages carry realized tabular results,
        # while raw input data remain excluded.
        if profile_id in {"reproducibility_package", "reviewer_package"}:
            derivatives = outdir / "derivatives"
            if derivatives.exists():
                for result_file in sorted(derivatives.rglob("*")):
                    if is_visible_data_file(result_file, root=outdir):
                        add_portable_file(zf, result_file, result_file.relative_to(outdir).as_posix())
                # A processed-Hb rerun needs the reviewed spatial mapping but
                # never the raw signal. The realized annotation table is a
                # portable, hash-audited copy of that mapping.
                realized_mapping = (
                    derivatives
                    / "processed_hb_first_level"
                    / "processed_hb_window_features"
                    / "channel_annotation_table.csv"
                )
                mapping_member = "fnirs_re_channel_layout_mapping.csv"
                if realized_mapping.is_file() and mapping_member not in zf.namelist():
                    add_portable_file(zf, realized_mapping, mapping_member)
            for frozen_root in (outdir / "frozen_inputs", outdir / "compiled" / "frozen_inputs"):
                if frozen_root.exists():
                    for frozen_file in sorted(frozen_root.iterdir()):
                        add_portable_file(zf, frozen_file, f"frozen_inputs/{frozen_file.name}")
                    break

        # Carry normalized declarations for local Atoms used by this Flow.
        # These files are provenance; package import never auto-installs them.
        for atom_root in (outdir / "method_atoms", outdir / "compiled" / "method_atoms"):
            if not atom_root.exists():
                continue
            for definition in sorted(atom_root.rglob("*.json")):
                if not is_visible_data_file(definition, root=atom_root):
                    continue
                member = f"method_atoms/{definition.relative_to(atom_root).as_posix()}"
                if is_excluded(member, definition.stat().st_size):
                    continue
                findings = find_absolute_path_records(definition)
                if findings:
                    raise ValueError(
                        f"Local MethodAtom definition contains a machine-local path: {member}: {findings[0]}"
                    )
                zf.write(
                    definition,
                    member,
                )
            break

        # Recommendation decisions are immutable provenance. Include only the
        # selected decision (never the full candidate/context payload) when a
        # compiled project provides one.
        recommendation_candidates = [
            outdir / "recommendation_decision.json",
            outdir / "compiled" / "recommendation_decision.json",
        ]
        for recommendation_path in recommendation_candidates:
            if recommendation_path.exists():
                add_portable_file(zf, recommendation_path, "recommendation_decision.json")
                break

        # Add any .md reports if profile includes them
        if profile.include_reports:
            for md_file in outdir.glob("*.md"):
                if is_macos_metadata_path(md_file.name):
                    continue
                if md_file.name not in [f for f in profile.include_patterns if f.endswith(".md")]:
                    add_portable_file(zf, md_file, md_file.name)

        # Add provenance log if profile includes it
        if profile.include_provenance:
            candidates = [
                outdir / "provenance_log.json",
                outdir / "logs" / "provenance_log.json",
            ]
            for candidate in candidates:
                if candidate.exists():
                    add_portable_file(zf, candidate, candidate.name)
                    break

        # Add failure manifest if profile includes it
        if profile.include_failure_manifest:
            candidates = [
                outdir / "failure_manifest.json",
                outdir / "logs" / "failure_manifest.json",
            ]
            for candidate in candidates:
                if candidate.exists():
                    add_portable_file(zf, candidate, candidate.name)
                    break

        # Add data manifest relink instructions
        relink_content: dict[str, Any] = {
            "relink_instructions": (
                "Bind the external-data:// dataset URI to a local data directory "
                "with the import or relink-data command before rerunning."
            ),
            "profile": profile_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "fnirs_flow_version": fnirs_flow.__version__,
        }

        # Detect AI involvement from flow metadata
        plan_path = outdir / "plan.json"
        compiled_plan_path = outdir / "compiled" / "plan.json"
        for candidate in [plan_path, compiled_plan_path]:
            if candidate.exists():
                try:
                    plan_data = json.loads(candidate.read_text(encoding="utf-8"))
                    flow_meta = plan_data.get("metadata") or plan_data.get("flow", {}).get("metadata", {})
                    ai_gen = flow_meta.get("ai_generation")
                    if ai_gen:
                        relink_content["ai_assisted"] = True
                        relink_content["ai_generation"] = ai_gen

                    # Add backend information
                    backend_info = {}
                    for atom in plan_data.get("preprocessing_atoms", []) + plan_data.get("analysis_atoms", []):
                        if atom.get("backend_id"):
                            backend_id = atom["backend_id"]
                            if backend_id not in backend_info:
                                backend_info[backend_id] = {
                                    "operations": [],
                                    "version_spec": atom.get("backend_version_spec", ""),
                                }
                            backend_info[backend_id]["operations"].append(atom.get("operation", ""))

                    if backend_info:
                        relink_content["backends"] = backend_info

                except (json.JSONDecodeError, KeyError):
                    pass
                break

        write_generated(zf, "RELINK_INSTRUCTIONS.json", json.dumps(relink_content, indent=2))
        if path_rewrites:
            output = io.StringIO(newline="")
            writer = csv.DictWriter(
                output,
                fieldnames=["member", "column", "original_sha256", "original_basename", "replacement"],
            )
            writer.writeheader()
            writer.writerows(path_rewrites)
            # Policy and audit records always accompany the exported members.
            zf.writestr("portable_path_rewrites.csv", output.getvalue())

    # Write an authoritative package manifest after all profile files are known.
    with zipfile.ZipFile(package_path, "r") as zf:
        file_manifest = {name: {"sha256": _hash_member(zf, name)} for name in zf.namelist() if name != "manifest.json"}
    file_manifest["manifest.json"] = {"sha256": ""}
    manifest = {
        "schema_version": "1.0.0",
        "profile": profile_id,
        "files": file_manifest,
        "size_policy": size_policy.to_dict(),
        "excluded_members": list(excluded.values()),
    }
    with zipfile.ZipFile(package_path, "a", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))

    with zipfile.ZipFile(package_path, "r") as zf:
        infos = zf.infolist()
        uncompressed_size = sum(info.file_size for info in infos)
    exceeded = ""
    if (
        package_path.stat().st_size > size_policy.max_package_bytes
        or uncompressed_size > size_policy.max_uncompressed_bytes
    ):
        exceeded = f"{size_policy.max_package_bytes / 1024**2:g} MiB package/extracted-size limit"
    elif any(info.file_size > size_policy.max_member_bytes for info in infos):
        exceeded = f"{size_policy.max_member_bytes / 1024**2:g} MiB member size limit"
    if exceeded:
        largest = "; ".join(
            f"{info.filename} ({info.file_size} bytes)"
            for info in sorted(infos, key=lambda info: info.file_size, reverse=True)[:5]
        )
        package_path.unlink(missing_ok=True)
        raise ValueError(
            f"Export package exceeds the declared size policy: {exceeded}. "
            f"Largest 5 members: {largest}. "
            "Use --max-size-mb / --max-member-mb to raise limits or --exclude-name to omit members."
        )

    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            # The exporter owns these limits: they come from explicit CLI/API
            # arguments, not from an archive received from another source.
            validate_archive_size(zf, package_path.stat().st_size, trusted=True)
    except ValueError:
        package_path.unlink(missing_ok=True)
        raise

    os.replace(package_path, final_path)
    return final_path


def _hash_member(zf: zipfile.ZipFile, member: str) -> str:
    digest = hashlib.sha256()
    with zf.open(member) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def get_package_contents(package_path: str | Path) -> list[str]:
    """List contents of a .fnirsflow.zip package."""
    with zipfile.ZipFile(package_path, "r") as zf:
        return zf.namelist()
