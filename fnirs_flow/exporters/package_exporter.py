"""Create a .fnirsflow.zip package for reproduction, review and submission."""

from __future__ import annotations

import csv
import fnmatch
import hashlib
import io
import json
import zipfile
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol, TextIO, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field, ValidationError

import fnirs_flow
from fnirs_flow.domain.ai_models import AIAcceptedAdvice
from fnirs_flow.execution.analysis_methods import (
    METHODS_FILE,
    PROCESSED_METHODS_FILE,
    plan_methods_text,
    saved_methods_file,
)
from fnirs_flow.execution.method_files import has_execution
from fnirs_flow.execution.processed_hb_inputs import FROZEN_WINDOW_DIR, read_record_window_config
from fnirs_flow.exporters.package_policy import (
    EXPORT_PROFILE,
    MAX_MEMBER_BYTES,
    MAX_PACKAGE_BYTES,
    SizePolicy,
    required_package_files,
    validate_archive_size,
    validate_export_profile,
)
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path, is_visible_data_file, sha256_file
from fnirs_flow.infrastructure.portability import (
    SIGNAL_OR_WORK_EXTENSIONS,
    TABULAR_EXTENSIONS,
    TRACKABLE_EXTENSIONS,
    feature_freeze_identity_sha256,
    find_absolute_path_records,
    find_tabular_absolute_path_records,
    is_absolute_local_path,
    is_checksummed_atom_output,
    portable_csv_field_limit,
    portable_json_value,
)
from fnirs_flow.infrastructure.qc_artifacts import iter_recording_qc_files
from fnirs_flow.infrastructure.scientific_paths import (
    SCIENTIFIC_RECEIPTS,
    compact_scientific_paths,
    remap_scientific_references,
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


PACKAGE_PROFILES: dict[str, PackageProfile] = {
    EXPORT_PROFILE: PackageProfile(
        profile_id=EXPORT_PROFILE,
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
}


def get_package_profile(profile_id: str) -> PackageProfile:
    """Resolve old export requests to the current package format."""
    validate_export_profile(profile_id)
    return PACKAGE_PROFILES[EXPORT_PROFILE]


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
    processed = portable.get("data_branch") == "vendor_processed_hb"
    dataset_id = str(portable.get("dataset_id") or ("vendor-processed-hb" if processed else "dataset"))
    portable["dataset_id"] = dataset_id
    old_root_text = str(portable.get("local_root", ""))
    old_root = Path(old_root_text) if old_root_text else None
    portable["local_root"] = ""
    portable["external_data_uri_prefix"] = f"external-data://{dataset_id}/"
    portable["requires_data_binding"] = True
    if processed:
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
            for field, checksum in (("signal_uri", "input_sha256"), ("artifact_mask_uri", "artifact_mask_sha256")):
                value = str(run.get(field) or "")
                if value:
                    relative = _portable_relative_path(value, old_root)
                    if not relative:
                        if not Path(value).is_absolute() or not run.get(checksum):
                            raise ValueError(f"Missing portable identity for {field}")
                        relative = Path(value).name
                    run[field] = str(create_external_data_uri(dataset_id, relative))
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
            portable_run = create_external_data_uri(dataset_id, relative)
            uri = str(portable_run)
            run["relative_path"] = portable_run.path.as_posix()
            run["path"] = uri
            run["uri"] = uri

        events_relative = _portable_relative_path(
            str(run.get("events_uri") or run.get("events_path", "")), old_root
        )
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
    output = io.StringIO(newline="")
    rewrites = list(_write_portable_table(source, project_root, output))
    return output.getvalue().encode("utf-8"), rewrites


def _write_portable_table(source: Path, project_root: Path, output: TextIO) -> Generator[dict, None, None]:
    delimiter = "\t" if source.suffix.lower() == ".tsv" else ","
    root = project_root.resolve()
    with portable_csv_field_limit():
        with source.open(newline="", encoding="utf-8-sig") as stream:
            first_line = stream.readline()
            stream.seek(0)
            newline = "\r\n" if first_line.endswith("\r\n") else "\r" if first_line.endswith("\r") else "\n"
            reader = csv.reader(stream, delimiter=delimiter)
            writer = csv.writer(output, delimiter=delimiter, lineterminator=newline)
            header = next(reader, None)
            if header is None:
                return
            indices = None
            if source.name == "analysis_table.csv" and source.parent.name == "group":
                # Older projects persisted every participant column, including contact details.
                allowed = {
                    "participant_id", "source_atom_id", "roi", "channel", "chromophore", "source_contrast", "beta",
                }
                spec = source.with_name("group_design_spec.json")
                if spec.is_file() and not spec.is_symlink():
                    design = json.loads(spec.read_bytes())
                    for key in ("group_column", "condition_column", "pair_id_column", "cluster_column"):
                        if design.get(key):
                            allowed.add(design[key])
                    for key in ("factors", "covariates", "within_subject_factors", "random_effects"):
                        allowed.update(design.get(key, []))
                indices = [index for index, name in enumerate(header) if name in allowed]
                header = [header[index] for index in indices]
            writer.writerow(header)
            legacy = source.name in {"input_provenance.csv", "run_manifest.csv", "input_manifest.csv"}
            for row in reader:
                if indices is not None:
                    row = [row[index] if index < len(row) else "" for index in indices]
                for index, original in enumerate(row):
                    column = header[index] if index < len(header) else f"column {index + 1}"
                    value = original
                    if legacy and column == "local_path":
                        value = ""
                    elif (
                        (source.name == "input_provenance.csv" and column == "input_uri")
                        or (source.name == "run_manifest.csv" and column == "fnirs_signal_uri")
                    ) and value and not value.startswith(("project://", "external-data://")):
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
                        yield {
                            "column": column,
                            "original_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
                            "original_basename": _local_basename(original),
                            "replacement": value,
                        }
                writer.writerow(row)


def export_package(
    outdir: str | Path,
    package_path: str | Path,
    profile_id: str = EXPORT_PROFILE,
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
        profile_id: Optional legacy identifier. All exports use the reproducibility package.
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
    destination = Path(package_path)
    profile = get_package_profile(profile_id)
    if not exclude_raw_data:
        raise ValueError("Raw signal data cannot be embedded in a .fnirsflow package")
    size_limit = MAX_PACKAGE_BYTES if max_package_bytes is None else max_package_bytes
    size_policy = SizePolicy(
        max_package_bytes=size_limit,
        max_member_bytes=MAX_MEMBER_BYTES if max_member_bytes is None else max_member_bytes,
        max_uncompressed_bytes=size_limit,
    )
    with TemporaryDirectory(dir=destination.parent, prefix=".fnirsflow-export-") as stage:
        staged_package = Path(stage) / "package.zip"
        _write_package(
            Path(outdir), staged_package, profile, size_policy,
            exclude_members=exclude_members, selected_snapshot=selected_snapshot,
            selected_attempt=selected_attempt, snapshot_history=snapshot_history, attempt_history=attempt_history,
        )
        staged_package.replace(destination)
    return destination


def _write_package(
    outdir: Path,
    package_path: Path,
    profile: PackageProfile,
    size_policy: SizePolicy,
    *,
    exclude_members: Sequence[str],
    selected_snapshot: Mapping[str, Any] | None,
    selected_attempt: Mapping[str, Any] | None,
    snapshot_history: Sequence[Mapping[str, Any]],
    attempt_history: Sequence[Mapping[str, Any]],
) -> None:
    excluded, aliases = _write_package_members(
        outdir, package_path.parent, profile, zipfile.ZipFile(package_path, "w", zipfile.ZIP_DEFLATED),
        exclude_members=exclude_members, selected_snapshot=selected_snapshot, selected_attempt=selected_attempt,
        snapshot_history=snapshot_history, attempt_history=attempt_history,
    )
    # The manifest describes bytes actually stored in the ZIP, including generated members.
    with zipfile.ZipFile(package_path, "r") as zf:
        files = {name: {"sha256": _hash_member(zf, name)} for name in zf.namelist() if name != "manifest.json"}
    manifest = _package_manifest(profile, size_policy, files, excluded, aliases)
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
        raise ValueError(
            f"Export package exceeds the declared size policy: {exceeded}. "
            f"Largest 5 members: {largest}. "
            "Use --max-size-mb / --max-member-mb to raise limits or --exclude-name to omit members."
        )

    with zipfile.ZipFile(package_path, "r") as zf:
        validate_archive_size(zf, package_path.stat().st_size, allow_large_package=True)


class _PackageMembers(Protocol):
    def write(self, filename: Path, name: str, /) -> None: ...

    def writestr(self, name: str, data: str | bytes, /) -> None: ...

    def namelist(self) -> list[str]: ...


def _write_package_members(
    outdir: Path,
    scratch: Path,
    profile: PackageProfile,
    members: AbstractContextManager[_PackageMembers],
    *,
    exclude_members: Sequence[str],
    selected_snapshot: Mapping[str, Any] | None,
    selected_attempt: Mapping[str, Any] | None,
    snapshot_history: Sequence[Mapping[str, Any]],
    attempt_history: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    profile_id = profile.profile_id
    derivatives = outdir / "derivatives"
    if not derivatives.exists() and (outdir / "import_metadata.json").is_file():
        derivatives = outdir / "compiled" / "derivatives"
    result_files = {
        path.relative_to(derivatives.parent).as_posix(): path
        for path in sorted(derivatives.rglob("*")) if is_visible_data_file(path, root=outdir)
        and path.name not in {"participant_table_preview.json", "participant_table.snapshot"}
    }
    aliases = compact_scientific_paths(result_files)
    run_scoped = selected_attempt is not None and bool(selected_attempt.get("run_evidence_source"))
    excluded: dict[str, dict[str, Any]] = {}
    table_path = scratch / "table.tmp"
    path_audit = scratch / "portability-audit.tmp"
    window_members: set[str] = set()
    # Derive the receipt from the exact documents selected for this export.
    exported_inputs: dict[str, dict[str, Any]] = {}
    mapping_member = "fnirs_re_channel_layout_mapping.csv"
    realized_mapping = (
        derivatives / "processed_hb_first_level" / "processed_hb_window_features"
        / "channel_annotation_table.csv"
    )

    def sources(name: str, *directories: str) -> list[Path]:
        return [outdir / directory / name for directory in directories]

    def is_excluded(arcname: str, size_bytes: int) -> bool:
        member = aliases.get(arcname, arcname)
        if any(
            fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(Path(name).name, pattern)
            for pattern in exclude_members for name in (arcname, member)
        ):
            excluded[member] = {"name": member, "size_bytes": size_bytes, "reason": "user_excluded"}
            return True
        return False

    report_root = derivatives.parent
    recorded = has_execution(report_root)
    methods_report = saved_methods_file(
        report_root, run_id=str(selected_attempt["attempt_id"]) if run_scoped and selected_attempt else None,
        exclude=is_excluded,
    ) if profile.include_reports else None

    def write_generated(zf: _PackageMembers, arcname: str, content: str) -> None:
        if not is_excluded(arcname, len(content.encode("utf-8"))):
            zf.writestr(arcname, content)

    def freeze_record_windows(zf: _PackageMembers, manifest: dict[str, Any], source: Path) -> None:
        for run in manifest.get("runs", []):
            uri = run.get("window_set_uri")
            if not uri or not run.get("analysis_included"):
                continue
            record_id = run.get("fnirs_record_id", "")
            try:
                content, digest = read_record_window_config(
                    uri, run.get("window_set_sha256") or "", source.parent, manifest.get("local_root")
                )
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot freeze the window set for record {record_id}: {exc}") from exc
            member = f"{FROZEN_WINDOW_DIR}/{digest}.json"
            if member not in window_members:
                if is_excluded(member, len(content)):
                    raise ValueError(f"Cannot exclude the frozen window set required by record {record_id}")
                findings = find_absolute_path_records(Path(member), content=content)
                if findings:
                    raise ValueError(f"Record {record_id} has a non-portable window set: {findings[0]}")
                zf.writestr(member, content)
                window_members.add(member)
            run["window_set_uri"] = member
            run["window_set_sha256"] = digest

    def add_portable_file(zf: _PackageMembers, source: Path, arcname: str) -> None:
        if source.name in {"participant_table_preview.json", "participant_table.snapshot"}:
            return
        if not source.is_file() or source.name.upper().endswith("_RE.TXT"):
            return
        if arcname in (METHODS_FILE, PROCESSED_METHODS_FILE) and source != methods_report:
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
        arcname = aliases.get(arcname, arcname)
        if is_checksummed_atom_output(arcname) or arcname in (METHODS_FILE, PROCESSED_METHODS_FILE):
            findings = find_absolute_path_records(source)
            if findings:
                raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
            zf.write(source, arcname)
            return
        suffix = source.suffix.lower()
        if suffix in TABULAR_EXTENSIONS:
            # Portable frozen tables are hash-bound to the analysis. Re-encoding
            # quoted cells or stripping a BOM would change the input identity.
            if arcname.startswith("frozen_inputs/") and not find_absolute_path_records(source):
                zf.write(source, arcname)
                return
            try:
                with (
                    table_path.open("w+", encoding="utf-8", newline="") as table,
                    path_audit.open("a", encoding="utf-8", newline="") as audit,
                ):
                    writer = csv.DictWriter(
                        audit, fieldnames=["member", "column", "original_sha256", "original_basename", "replacement"]
                    )
                    with closing(_write_portable_table(source, outdir, table)) as rewrites:
                        for rewrite in rewrites:
                            if audit.tell() == 0:
                                writer.writeheader()
                            writer.writerow({"member": arcname, **rewrite})
                    table.seek(0)
                    findings = find_tabular_absolute_path_records(table, suffix)
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"Package file is not UTF-8 text: {arcname}; re-encode it or exclude it with --exclude-name"
                ) from exc
            if findings:
                raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
            zf.write(table_path, arcname)
            return
        if source.suffix.lower() == ".json":
            try:
                payload = json.loads(source.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
            else:
                if source.name == "data_manifest.json":
                    if payload.get("data_branch") == "vendor_processed_hb":
                        freeze_record_windows(zf, payload, source)
                    payload = _portable_data_manifest(payload)
                elif (
                    source.name == "processed_hb_preset.json"
                    and realized_mapping.is_file()
                    and not is_excluded(mapping_member, realized_mapping.stat().st_size)
                ):
                    payload["channel_annotation_path"] = mapping_member
                elif (
                    source.name.startswith("feature_freeze_manifest")
                    and isinstance(payload, dict)
                    and "freeze_identity_sha256" in payload
                ):
                    command = payload.get("command")
                    if isinstance(command, str) and portable_json_value(command) != command:
                        # The original command and its identity remain in the source freeze.
                        payload["command"] = "<machine-local command omitted>"
                        try:
                            payload["freeze_identity_sha256"] = feature_freeze_identity_sha256(payload)
                        except KeyError as exc:
                            raise ValueError(f"Incomplete feature freeze manifest: {arcname}") from exc
                payload = _portable_project_json(payload, outdir)
                if arcname in SCIENTIFIC_RECEIPTS:
                    payload = remap_scientific_references(payload, aliases)
                content = json.dumps(payload, indent=2).encode("utf-8")
                findings = find_absolute_path_records(source, content=content)
                if findings:
                    raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
                if arcname in {"flow.json", "plan.json"}:
                    if not isinstance(payload, dict):
                        raise ValueError(f"Package member {arcname} must be a JSON object")
                    exported_inputs[arcname] = payload
                zf.writestr(arcname, content)
                return
        findings = find_absolute_path_records(source)
        if findings:
            raise ValueError(f"Package file contains a machine-local path: {arcname}: {findings[0]}")
        zf.write(source, arcname)

    with members as zf:
        if selected_snapshot is not None:
            portable_snapshot = _portable_project_json(dict(selected_snapshot), outdir)
            write_generated(zf, "flow_snapshot.json", json.dumps(portable_snapshot, indent=2))
        if selected_attempt is not None:
            portable_attempt = remap_scientific_references(
                _portable_project_json(dict(selected_attempt), outdir), aliases,
            )
            write_generated(zf, "action_attempt.json", json.dumps(portable_attempt, indent=2))
        if snapshot_history:
            snapshot_lines = [
                json.dumps(_portable_project_json(dict(snapshot), outdir), sort_keys=True)
                for snapshot in snapshot_history
            ]
            write_generated(zf, "history/snapshots.jsonl", "\n".join(snapshot_lines) + "\n")
        if attempt_history:
            attempt_lines = [
                json.dumps(remap_scientific_references(_portable_project_json(dict(attempt), outdir), aliases),
                           sort_keys=True)
                for attempt in attempt_history
            ]
            write_generated(zf, "history/attempts.jsonl", "\n".join(attempt_lines) + "\n")

        run_members = {
            "flow.json": "compiled", "plan.json": "compiled", "execution_dag.json": "compiled",
            "data_manifest.json": "compiled", "artifact_manifest.json": "logs", "execution_summary.json": "logs",
        }
        for pattern in profile.include_patterns:
            # A retained execution revision may also contain root-level reports from other operations.
            location = run_members.get(pattern) if run_scoped or recorded else None
            candidates = sources(pattern, "", "logs", "compiled")
            if location and (run_scoped or (outdir / location / pattern).is_file()):
                candidates = sources(pattern, location)
            for candidate in candidates:
                if candidate.exists():
                    add_portable_file(zf, candidate, candidate.name)
                    break

        # Reproducibility and reviewer packages carry realized tabular results,
        # while raw input data remain excluded.
        for report in sorted(iter_recording_qc_files(outdir, include_channels=True)):
            add_portable_file(zf, report, report.relative_to(outdir).as_posix())
        if derivatives.exists():
            for name, result_file in result_files.items():
                add_portable_file(zf, result_file, name)
            # A processed-Hb rerun needs the reviewed spatial mapping but
            # never the raw signal. The realized annotation table is a
            # portable, hash-audited copy of that mapping.
            if realized_mapping.is_file() and mapping_member not in zf.namelist():
                add_portable_file(zf, realized_mapping, mapping_member)
        for frozen_root in (outdir / "frozen_inputs", outdir / "compiled" / "frozen_inputs"):
            if frozen_root.exists():
                for frozen_file in sorted(frozen_root.iterdir()):
                    add_portable_file(zf, frozen_file, f"frozen_inputs/{frozen_file.name}")
                break

        # Carry normalized declarations for local Atoms used by this Flow.
        # These files are provenance; package import never auto-installs them.
        for declaration in sources("method_atom_manifest.json", "", "logs", "compiled"):
            if not declaration.is_file():
                continue
            declared = json.loads(declaration.read_text(encoding="utf-8")).get("embedded_local_atoms", [])
            allowed = {record["path"] for record in declared}
            atom_root = declaration.parent / "method_atoms"
            for definition in sorted(atom_root.rglob("*.json")):
                if not is_visible_data_file(definition, root=atom_root):
                    continue
                member = f"method_atoms/{definition.relative_to(atom_root).as_posix()}"
                if member not in allowed or is_excluded(member, definition.stat().st_size):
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

        # A plan export has no execution receipts. Keep the prospective text
        # distinct from a run report and never substitute it for a missing archive.
        has_report = any(name in zf.namelist() or name in excluded for name in (METHODS_FILE, PROCESSED_METHODS_FILE))
        if profile.include_reports and not run_scoped and not has_report and not recorded:
            dag_source = next((p for p in sources("execution_dag.json", "", "compiled") if p.is_file()), None)
            if dag_source and (description := plan_methods_text(dag_source.parent)):
                write_generated(zf, "methods.txt", description)

        # Add any .md reports if profile includes them
        if profile.include_reports:
            for md_file in outdir.glob("*.md"):
                if is_macos_metadata_path(md_file.name):
                    continue
                if md_file.name not in [f for f in profile.include_patterns if f.endswith(".md")]:
                    add_portable_file(zf, md_file, md_file.name)

        # Add provenance log if profile includes it
        if profile.include_provenance:
            directories = ("logs",) if run_scoped else ("", "logs")
            candidates = sources("provenance_log.json", *directories)
            for candidate in candidates:
                if candidate.exists():
                    add_portable_file(zf, candidate, candidate.name)
                    break

        # Add failure manifest if profile includes it
        if profile.include_failure_manifest:
            directories = ("logs",) if run_scoped else ("", "logs")
            candidates = sources("failure_manifest.json", *directories)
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

        # Carry an input requirement, never the original participant table.
        participant_refs = [
            derivatives / "group" / "participant_table_manifest.json",
            outdir / "compiled" / "participant_table_manifest.json",
            outdir / "participant_table_manifest.json",
        ]
        for reference in participant_refs:
            if not reference.is_file():
                continue
            metadata = json.loads(reference.read_text(encoding="utf-8"))
            digest = metadata.get("participant_input_sha256")
            if digest:
                relink_content["participant_input_sha256"] = digest
                break

        selected_flow = selected_snapshot.get("flow", {}) if selected_snapshot else {}
        if not selected_flow:
            selected_flow = exported_inputs.get("flow.json", {})
        generation = (selected_flow.get("metadata") or {}).get("ai_generation")
        parameter_records = []
        for atom in selected_flow.get("flow_atoms", []):
            config = atom.get("config") or {}
            advice_by_parameter = (atom.get("metadata") or {}).get("ai_parameter_sources") or {}
            if not isinstance(advice_by_parameter, dict):
                continue
            for key, value in advice_by_parameter.items():
                try:
                    acceptance = AIAcceptedAdvice.model_validate(value)
                except ValidationError:
                    continue
                if key in acceptance.applied and key in config and config[key] == acceptance.applied[key]:
                    parameter_records.append({
                        "atom_id": atom.get("id"), "parameter": key, "acceptance": acceptance.model_dump(mode="json"),
                    })
        participant_record = None
        table_directories = ("compiled",) if run_scoped else ("", "compiled")
        for source in sources("participant_table_manifest.json", *table_directories):
            if source.is_file():
                try:
                    participant_record = AIAcceptedAdvice.model_validate(
                        json.loads(source.read_text(encoding="utf-8")).get("ai_assistance")
                    ).model_dump(mode="json")
                except (ValidationError, ValueError):
                    pass
                break
        if generation or parameter_records or participant_record:
            external_flow = bool(generation and generation.get("generation_source") == "external_model")
            relink_content.update(
                ai_generated_flow=external_flow, ai_assisted_parameters=bool(parameter_records),
                ai_assisted=bool(external_flow or parameter_records or participant_record),
            )
            if generation:
                relink_content["ai_generation"] = generation
            if parameter_records:
                relink_content["ai_parameter_sources"] = parameter_records
            if participant_record:
                relink_content["ai_participant_mapping"] = participant_record

        plan_data = exported_inputs.get("plan.json", {})
        backend_info: dict[str, dict[str, Any]] = {}
        atoms = plan_data.get("method_atoms") or [
            atom for key in ("preprocessing_atoms", "analysis_atoms", "output_atoms")
            for atom in (plan_data.get(key) or [])
        ]
        for atom in atoms:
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

        write_generated(zf, "RELINK_INSTRUCTIONS.json", json.dumps(relink_content, indent=2))
        if path_audit.is_file() and path_audit.stat().st_size:
            # Policy and audit records always accompany the exported members.
            zf.write(path_audit, "portable_path_rewrites.csv")

    return list(excluded.values()), aliases


def _package_manifest(
    profile: PackageProfile, size_policy: SizePolicy, files: dict[str, dict[str, str]], excluded: list[dict[str, Any]],
    aliases: dict[str, str],
) -> dict[str, Any]:
    missing = sorted(set(required_package_files(profile.profile_id)) - {"manifest.json"} - files.keys())
    if missing:
        raise ValueError("Missing required package files: " + ", ".join(missing))
    return {
        "schema_version": "1.0.0",
        "profile": profile.profile_id,
        "files": {**files, "manifest.json": {"sha256": ""}},
        "size_policy": size_policy.to_dict(),
        "excluded_members": excluded,
        **({"scientific_paths": aliases} if aliases else {}),
    }


class _MemberDigests:
    def __init__(self) -> None:
        self.files: dict[str, dict[str, str]] = {}
        self.relink: dict[str, Any] = {}

    def _add(self, name: str, digest: str) -> None:
        if name in self.files:
            raise ValueError(f"Package contains duplicate paths: {name}")
        self.files[name] = {"sha256": digest}

    def write(self, filename: Path, name: str, /) -> None:
        self._add(name, sha256_file(filename))

    def writestr(self, name: str, data: str | bytes, /) -> None:
        content = data.encode("utf-8") if isinstance(data, str) else data
        self._add(name, hashlib.sha256(content).hexdigest())
        if name == "RELINK_INSTRUCTIONS.json":
            self.relink = json.loads(content)

    def namelist(self) -> list[str]:
        return list(self.files)


def _package_content(manifest: dict[str, Any], relink: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    # Preserve every member name. Compare the generated relink record independently
    # because its creation time changes between a review and the actual export.
    files = dict(manifest["files"])
    if "RELINK_INSTRUCTIONS.json" not in files:
        raise ValueError("Package manifest is missing the relink instructions.")
    files["RELINK_INSTRUCTIONS.json"] = {"sha256": ""}
    return {**manifest, "files": files}, {key: value for key, value in relink.items() if key != "created_at"}


def read_single_run_content(path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Read content identity from a ZIP whose integrity the caller has checked."""
    with zipfile.ZipFile(path) as package:
        return _package_content(json.loads(package.read("manifest.json")),
                                json.loads(package.read("RELINK_INSTRUCTIONS.json")))


def expected_package_content(
    outdir: Path, snapshot: Mapping[str, Any], attempt: Mapping[str, Any] | None,
    *, snapshot_history: Sequence[Mapping[str, Any]] = (), attempt_history: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply the real package writer to a digest sink, without creating a ZIP."""
    profile = get_package_profile(EXPORT_PROFILE)
    size_policy = SizePolicy(max_uncompressed_bytes=MAX_PACKAGE_BYTES)
    digests = _MemberDigests()
    with TemporaryDirectory(prefix="fnirs-export-content-") as scratch:
        excluded, aliases = _write_package_members(
            outdir, Path(scratch), profile, nullcontext(digests), exclude_members=(),
            selected_snapshot=snapshot, selected_attempt=attempt,
            snapshot_history=snapshot_history, attempt_history=attempt_history,
        )
    return _package_content(_package_manifest(profile, size_policy, digests.files, excluded, aliases), digests.relink)


def package_review_id(
    project_id: str, run_id: str | None, content: tuple[dict[str, Any], dict[str, Any]],
) -> str:
    """Bind a review to the portable member hashes, including the snapshot and run receipt."""
    return canonical_json_sha256({"project_id": project_id, "run_id": run_id, "content": content})


def expected_single_run_content(
    outdir: Path, snapshot: Mapping[str, Any], attempt: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    return expected_package_content(outdir, snapshot, attempt)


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
