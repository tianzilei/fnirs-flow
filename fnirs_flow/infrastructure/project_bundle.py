"""Infrastructure implementation of editable single-file project bundles."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from fnirs_flow.domain.errors import ProjectBundleError, ProjectLockTimeoutError
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.filesystem import (
    is_macos_metadata_path,
    macos_metadata_ignore,
    remove_macos_metadata_entries,
    remove_macos_metadata_paths,
)
from fnirs_flow.infrastructure.portability import (
    TEXT_EXTENSIONS,
    find_absolute_path_records,
    is_trackable_bundle_path,
    portable_json_value,
)

logger = logging.getLogger(__name__)


BUNDLE_SUFFIX = ".fnirsflow"
BUNDLE_MANIFEST = "bundle_manifest.json"
BUNDLE_SCHEMA_VERSION = "1.1.0"
SUPPORTED_BUNDLE_SCHEMA_VERSIONS = {"1.0.0", BUNDLE_SCHEMA_VERSION}
MAX_BUNDLE_FILES = 5_000
MAX_BUNDLE_BYTES = 10 * 1024**2
MAX_BUNDLE_UNCOMPRESSED_BYTES = MAX_BUNDLE_BYTES
MAX_BUNDLE_MANIFEST_BYTES = 1024**2
MAX_PROJECT_METADATA_BYTES = MAX_BUNDLE_MANIFEST_BYTES  # Compatibility alias for the list metadata budget.
MAX_MEMBER_BYTES = 8 * 1024**2  # single file must not exceed 8 MiB
MAX_COMPRESSION_RATIO = 1000  # reject zip-bomb-like ratios
_PROJECT_LIST_FIELDS = ("id", "name", "description")


class ProjectBundleCapacityError(ProjectBundleError):
    """Raised when a project revision exceeds the editable storage budget."""

    code = "PROJECT_BUNDLE_CAPACITY_EXCEEDED"


def _project_list_metadata(raw: str | bytes) -> dict[str, str]:
    project = json.loads(raw)
    if not isinstance(project, dict):
        raise ProjectBundleError("Project metadata must be a JSON object")
    summary: dict[str, str] = {}
    for field in _PROJECT_LIST_FIELDS:
        if field in project:
            value = project[field]
            if not isinstance(value, str):
                raise ProjectBundleError(f"Invalid project metadata field: {field}")
            summary[field] = value
    return summary


_PROJECT_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def validate_project_id(project_id: str) -> str:
    """Reject IDs that are unsafe as workspace or archive path components."""
    if not _PROJECT_ID_PATTERN.fullmatch(project_id) or project_id.endswith("."):
        raise ValueError(f"invalid project_id: {project_id!r}")
    return project_id


class ProjectBundleManager:
    """Own canonical bundles and their hidden, disposable working copies."""

    def __init__(self, base_dir: Path, *, retained_versions: int = 10) -> None:
        self.base_dir = Path(base_dir)
        self.workspace_root = self.base_dir / ".workspaces"
        self.version_root = self.base_dir / ".versions"
        self.temp_root = self.base_dir / ".tmp"
        self.retained_versions = retained_versions
        for directory in (self.base_dir, self.workspace_root, self.version_root, self.temp_root):
            directory.mkdir(parents=True, exist_ok=True)

    def bundle_path(self, project_id: str) -> Path:
        return self.base_dir / f"{validate_project_id(project_id)}{BUNDLE_SUFFIX}"

    def workspace_path(self, project_id: str) -> Path:
        return self.workspace_root / validate_project_id(project_id)

    def migrate_legacy_directories(self) -> list[str]:
        """Move legacy visible project folders into managed workspaces and bundle them.

        Uses staging to ensure atomicity: the original directory is only removed
        after the bundle is successfully created.
        """
        migrated: list[str] = []
        staging_root = self.base_dir / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        registry = get_lock_registry(self.base_dir / ".locks")

        for candidate in sorted(self.base_dir.iterdir()):
            if not candidate.is_dir() or candidate.name.startswith("."):
                continue
            if not (candidate / "project.json").is_file():
                continue
            project_id = candidate.name
            try:
                workspace = self.workspace_path(project_id)
            except ValueError:
                logger.warning("Skipping legacy project with invalid ID %r", project_id)
                continue
            try:
                holder, lock = registry.acquire_write(project_id, "legacy_folder_migration", timeout=0)
            except ProjectLockTimeoutError:
                continue
            except OSError:
                logger.warning("Could not lock legacy project '%s' for migration", project_id, exc_info=True)
                continue

            # Use staging for atomic migration
            staging = staging_root / f"{project_id}-{uuid4().hex}"
            try:
                if (
                    workspace.exists() or self.bundle_path(project_id).exists()
                    or not (candidate / "project.json").is_file()
                ):
                    continue
                shutil.copytree(candidate, staging, symlinks=True, ignore=macos_metadata_ignore)
                # Leave the original intact when the lightweight bundle cannot retain every file.
                if any(
                    path.is_symlink() or (path.is_file() and not is_trackable_bundle_path(
                        PurePosixPath(path.relative_to(staging).as_posix())
                    ))
                    for path in staging.rglob("*")
                ):
                    raise ProjectBundleError("Legacy folder contains untrackable files")
                self._portableize_legacy_staging(staging)
                self.save_from_staging(
                    project_id, staging, reason="legacy_folder_migration", keep_previous=False
                )
                # Bundle created successfully — remove original
                shutil.rmtree(candidate)
                migrated.append(project_id)
            except Exception:
                # Migration failed — original is untouched
                logger.warning("Migration failed for legacy project '%s'", project_id, exc_info=True)
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)
                registry.release_write(project_id, holder, lock)

        return migrated

    @staticmethod
    def _portableize_legacy_staging(staging: Path) -> None:
        """Strip runtime-only local paths from legacy folders before bundling."""
        for path in sorted(staging.rglob("*.json")):
            if is_macos_metadata_path(path.relative_to(staging)):
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            portable = portable_json_value(payload)
            if portable != payload:
                path.write_text(json.dumps(portable, indent=2), encoding="utf-8")

    def read_bundle_header(self, bundle_path: Path) -> dict[str, Any]:
        """Read bounded project-list metadata without verifying or extracting payload files."""
        try:
            if bundle_path.stat().st_size > MAX_BUNDLE_BYTES:
                raise ProjectBundleError("Project bundle exceeds the 10 MiB size limit")
            with zipfile.ZipFile(bundle_path, "r") as archive:
                names = archive.namelist()
                if len(names) != len(set(names)):
                    raise ProjectBundleError("Project bundle contains duplicate paths")
                for name in names:
                    if name != BUNDLE_MANIFEST:
                        self._validate_member_path(name)
                if len(names) > MAX_BUNDLE_FILES:
                    raise ProjectBundleError("Project bundle contains too many files")
                if BUNDLE_MANIFEST not in names:
                    raise ProjectBundleError("Missing bundle manifest")
                manifest_info = archive.getinfo(BUNDLE_MANIFEST)
                if manifest_info.file_size > MAX_BUNDLE_MANIFEST_BYTES:
                    raise ProjectBundleError("Bundle manifest exceeds the header size limit")
                manifest = json.loads(archive.read(manifest_info))
                if not isinstance(manifest, dict):
                    raise ProjectBundleError("Bundle manifest must be an object")
                revision = manifest.get("revision", 0)
                if type(revision) is not int or revision < 0:
                    raise ProjectBundleError("Bundle revision must be a non-negative integer")

                if "project_metadata" in manifest:
                    summary = manifest["project_metadata"]
                    if not isinstance(summary, dict) or any(
                        key not in _PROJECT_LIST_FIELDS or not isinstance(value, str)
                        for key, value in summary.items()
                    ):
                        raise ProjectBundleError("Invalid project metadata in bundle manifest")
                elif "project.json" in names:
                    # Older bundles store list fields alongside full design history.
                    project_info = archive.getinfo("project.json")
                    if project_info.file_size + manifest_info.file_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                        raise ProjectBundleError("Project metadata exceeds the extracted bundle size limit")
                    manifest["project_metadata"] = _project_list_metadata(archive.read(project_info))

                # The file-level manifest can be large and is irrelevant to the project list.
                return {key: value for key, value in manifest.items() if key != "files"}
        except (zipfile.BadZipFile, json.JSONDecodeError, KeyError, OSError) as exc:
            raise ProjectBundleError(f"Cannot read bundle header: {exc}") from exc

    def list_project_ids(self) -> list[str]:
        return [
            path.name[: -len(BUNDLE_SUFFIX)] for path in sorted(self.base_dir.glob(f"*{BUNDLE_SUFFIX}"))
            if not is_macos_metadata_path(path.name)
            and _PROJECT_ID_PATTERN.fullmatch(path.name[: -len(BUNDLE_SUFFIX)])
            and not path.name[: -len(BUNDLE_SUFFIX)].endswith(".")
        ]

    def read_project_summary(self, project_id: str) -> dict[str, Any] | None:
        """Read one canonical project's bounded listing metadata."""
        if not _PROJECT_ID_PATTERN.fullmatch(project_id) or project_id.endswith("."):
            return None
        bundle = self.bundle_path(project_id)
        if not bundle.is_file():
            return None
        try:
            manifest = self.read_bundle_header(bundle)
            metadata = manifest.get("project_metadata", {})
            identity = metadata.get("id", manifest.get("project_id", project_id))
            if identity != project_id:
                raise ProjectBundleError(f"Bundle name/project id mismatch: {bundle.name} contains {identity!r}")
            return {
                "id": identity,
                "name": metadata.get("name", project_id),
                "description": metadata.get("description", ""),
                "revision": manifest.get("revision", 0),
                "integrity_status": "unknown",
                "last_verified_at": None,
                "verification_scope": "header",
            }
        except ProjectBundleError as exc:
            return self._failed_project_summary(project_id, exc)

    def _failed_project_summary(self, project_id: str, error: Exception) -> dict[str, Any]:
        logger.warning("Corrupt editable project '%s': %s", self.bundle_path(project_id).name, error)
        return {
            "id": project_id,
            "name": project_id,
            "description": f"Corrupt project: {error}",
            "integrity_status": "failed",
            "integrity_error": str(error),
        }

    def load_all(self, *, lazy: bool = True) -> dict[str, dict[str, Any]]:
        """Verify all canonical bundles and materialize fresh managed workspaces.

        If lazy=True, only read bundle headers without full extraction.
        If lazy=False, extract and verify all bundles (original behavior).
        """
        self.migrate_legacy_directories()
        project_ids = self.list_project_ids()
        if lazy:
            return {
                project_id: metadata for project_id in project_ids
                if (metadata := self.read_project_summary(project_id)) is not None
            }
        projects: dict[str, dict[str, Any]] = {}
        registry = get_lock_registry(self.base_dir / ".locks")
        for project_id in project_ids:
            try:
                with registry.write_lock(project_id, "materialize_project"):
                    workspace = self.extract_verified(project_id)
                    metadata = json.loads((workspace / "project.json").read_text(encoding="utf-8"))
                if metadata.get("id") != project_id:
                    bundle = self.bundle_path(project_id)
                    raise ProjectBundleError(f"Bundle name/project id mismatch: {bundle.name} contains "
                                             f"{metadata.get('id')!r}")
                metadata["integrity_status"] = "verified"
            except (ProjectBundleError, json.JSONDecodeError, OSError) as exc:
                metadata = self._failed_project_summary(project_id, exc)
            projects[project_id] = metadata
        return projects

    def save(self, project_id: str, *, reason: str, keep_previous: bool = True) -> dict[str, Any]:
        """Atomically replace the canonical bundle and retain a rolling full version."""
        workspace = self.workspace_path(project_id)
        metadata_path = workspace / "project.json"
        if not metadata_path.is_file():
            raise ProjectBundleError(f"Managed workspace has no project.json: {project_id}")

        bundle = self.bundle_path(project_id)
        previous_manifest: dict[str, Any] = {}
        bundle_was_valid = False
        if bundle.exists():
            # A normal edit cannot authorize recovery from a damaged canonical revision.
            previous_manifest = self.verify(bundle, expected_project_id=project_id)
            bundle_was_valid = True
        self._ensure_lossless_legacy_upgrade(previous_manifest, reason)
        revision = int(previous_manifest.get("revision", 0)) + 1
        saved_at = datetime.now(timezone.utc).isoformat()
        temp_fd, temp_name = tempfile.mkstemp(
            prefix=f"{project_id}-",
            suffix=f"{BUNDLE_SUFFIX}.tmp",
            dir=self.temp_root,
        )
        os.close(temp_fd)
        temp_path = Path(temp_name)
        try:
            remove_macos_metadata_paths(workspace)
            file_manifest: dict[str, dict[str, Any]] = {}
            previous_files: dict[str, dict[str, Any]] = previous_manifest.get("files", {})
            # Try to open the previous bundle for copying unchanged entries
            previous_archive: zipfile.ZipFile | None = None
            if bundle_was_valid and bundle.exists():
                try:
                    previous_archive = zipfile.ZipFile(bundle, "r")
                except (zipfile.BadZipFile, OSError):
                    previous_archive = None
            try:
                with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for source in self._iter_bundle_files(workspace):
                        relative = source.relative_to(workspace).as_posix()
                        try:
                            current_size = source.stat().st_size
                        except OSError as exc:
                            raise ProjectBundleError(f"Cannot inspect bundle member {relative}: {exc}") from exc
                        prev_entry = previous_files.get(relative)
                        # Change detection: skip re-read/re-compress if file is unchanged
                        if (prev_entry
                                and current_size == int(prev_entry.get("size", 0))
                                and previous_archive is not None):
                            cached_sha256 = prev_entry.get("sha256")
                            # Quick size match — now verify sha256
                            if cached_sha256 == self._compute_file_sha256(source):
                                try:
                                    compressed = previous_archive.read(relative)
                                    archive.writestr(relative, compressed)
                                    file_manifest[relative] = prev_entry
                                    continue
                                except KeyError:
                                    pass  # fall through to normal write
                        # File changed or not in previous manifest — write from scratch
                        digest = hashlib.sha256()
                        size = 0
                        with source.open("rb") as input_stream, archive.open(relative, "w") as output_stream:
                            while chunk := input_stream.read(1024 * 1024):
                                output_stream.write(chunk)
                                digest.update(chunk)
                                size += len(chunk)
                        file_manifest[relative] = {"sha256": digest.hexdigest(), "size": size}
                    manifest = {
                        "schema_version": BUNDLE_SCHEMA_VERSION,
                        "project_id": project_id,
                        "revision": revision,
                        "saved_at": saved_at,
                        "reason": reason,
                        "project_metadata": _project_list_metadata(metadata_path.read_bytes()),
                        "files": file_manifest,
                    }
                    archive.writestr(BUNDLE_MANIFEST, json.dumps(manifest, indent=2))
            finally:
                if previous_archive is not None:
                    previous_archive.close()

            compressed_size = temp_path.stat().st_size
            if compressed_size > MAX_BUNDLE_BYTES:
                raise ProjectBundleCapacityError("Project bundle exceeds the 10 MiB size limit")

            uncompressed_size = sum(int(f.get("size", 0)) for f in file_manifest.values())
            if compressed_size > 0 and uncompressed_size / compressed_size > MAX_COMPRESSION_RATIO:
                raise ProjectBundleError(
                    f"Compression ratio {uncompressed_size / compressed_size:.0f}:1 exceeds the "
                    f"{MAX_COMPRESSION_RATIO}:1 limit (possible zip bomb)"
                )

            self.verify(temp_path, expected_project_id=project_id)

            # fsync the temporary file to ensure durability (best-effort on Windows)
            try:
                with open(temp_path, "rb") as f:
                    os.fsync(f.fileno())
            except OSError:
                pass

            if keep_previous and bundle.exists() and bundle_was_valid:
                self._retain_previous(project_id, bundle, previous_manifest)

            # Atomic replace
            os.replace(temp_path, bundle)

            # fsync the parent directory to ensure the replace is durable
            parent_dir = bundle.parent
            try:
                dir_fd = os.open(parent_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                # Some systems don't support fsync on directories
                pass

            self._post_commit_cleanup(project_id)
            return manifest
        finally:
            temp_path.unlink(missing_ok=True)

    def verify(self, bundle_path: Path, *, expected_project_id: str | None = None) -> dict[str, Any]:
        """Validate archive paths, project identity, sizes, and SHA-256 checksums."""
        with self.open_verified(bundle_path, expected_project_id=expected_project_id) as (_, manifest):
            return manifest

    @contextmanager
    def open_verified(
        self, bundle_path: Path, *, expected_project_id: str | None = None,
    ) -> Iterator[tuple[zipfile.ZipFile, dict[str, Any]]]:
        """Keep the verified archive open so a concurrent save cannot change the revision read."""
        with ExitStack() as stack:
            try:
                source = stack.enter_context(bundle_path.open("rb"))
                if os.fstat(source.fileno()).st_size > MAX_BUNDLE_BYTES:
                    raise ProjectBundleError("Project bundle exceeds the 10 MiB size limit")
                archive = stack.enter_context(zipfile.ZipFile(source, "r"))
                manifest, names, manifest_size = self._verified_header(archive, expected_project_id)
                schema_version = manifest.get("schema_version")
                declared = manifest.get("files", {})
                if not isinstance(declared, dict) or not all(isinstance(value, dict) for value in declared.values()):
                    raise ProjectBundleError("Bundle file manifest must map paths to metadata objects")
                actual = {name for name in names if name != BUNDLE_MANIFEST}
                if actual != set(declared):
                    raise ProjectBundleError("Project bundle file manifest does not match archive contents")
                total_size = manifest_size
                for name, details in declared.items():
                    self._validate_member_path(name)
                    if schema_version == BUNDLE_SCHEMA_VERSION and not is_trackable_bundle_path(PurePosixPath(name)):
                        raise ProjectBundleError(f"Untrackable file in project bundle: {name}")
                    info = archive.getinfo(name)
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise ProjectBundleError(f"Symbolic links are not allowed: {name}")
                    declared_size = details.get("size")
                    if type(declared_size) is not int or info.file_size != declared_size:
                        raise ProjectBundleError(f"Size mismatch for {name}")
                    total_size += info.file_size
                    if total_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                        raise ProjectBundleCapacityError("Project bundle is too large when extracted")
                    digest = hashlib.sha256()
                    with archive.open(info) as stream:
                        while chunk := stream.read(1024 * 1024):
                            digest.update(chunk)
                    if digest.hexdigest() != details.get("sha256"):
                        raise ProjectBundleError(f"Checksum mismatch for {name}")
                    relative = PurePosixPath(name)
                    if (
                        schema_version == BUNDLE_SCHEMA_VERSION
                        and relative.parts[0] != "legacy"
                        and (
                            relative.suffix.lower() in TEXT_EXTENSIONS
                            or relative.name == "participant_table.snapshot"
                        )
                    ):
                        file_bytes = archive.read(info)
                        findings = find_absolute_path_records(
                            Path(name), content=file_bytes,
                        )
                        if findings:
                            raise ProjectBundleError(
                                f"Machine-local absolute path in {name}: {findings[0]}"
                            )
                if "project.json" not in declared:
                    raise ProjectBundleError("Project bundle has no project.json")
                summary = _project_list_metadata(archive.read("project.json"))
                if summary.get("id") != manifest.get("project_id"):
                    raise ProjectBundleError("Project metadata identity does not match bundle manifest")
                if "project_metadata" in manifest and manifest["project_metadata"] != summary:
                    raise ProjectBundleError("Bundle manifest project metadata does not match project.json")
                # Validate history integrity if history files are present
                self._verify_history_integrity(archive, names)
            except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, KeyError, OSError) as exc:
                raise ProjectBundleError(f"Unreadable project bundle {bundle_path.name}: {exc}") from exc
            yield archive, manifest

    def extract_verified(self, project_id: str) -> Path:
        """Replace the disposable workspace while the caller holds its project write lock."""
        workspace = self.workspace_path(project_id)
        with tempfile.TemporaryDirectory(dir=self.workspace_root, prefix=f".x{project_id}-") as directory:
            staging = Path(directory) / "workspace"
            self._extract_verified_to(self.bundle_path(project_id), project_id, staging)
            if workspace.exists():
                shutil.rmtree(workspace, ignore_errors=True)
            staging.replace(workspace)
        return workspace

    @staticmethod
    def _verified_header(
        archive: zipfile.ZipFile, expected_project_id: str | None,
    ) -> tuple[dict[str, Any], list[str], int]:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ProjectBundleError("Project bundle contains duplicate paths")
        if len(names) > MAX_BUNDLE_FILES:
            raise ProjectBundleCapacityError("Project bundle contains too many files")
        try:
            info = archive.getinfo(BUNDLE_MANIFEST)
        except KeyError as exc:
            raise ProjectBundleError(f"Missing {BUNDLE_MANIFEST}") from exc
        if info.file_size > MAX_BUNDLE_MANIFEST_BYTES:
            raise ProjectBundleCapacityError("Bundle manifest exceeds the header size limit")
        manifest = json.loads(archive.read(info))
        if not isinstance(manifest, dict) or manifest.get("schema_version") not in SUPPORTED_BUNDLE_SCHEMA_VERSIONS:
            raise ProjectBundleError("Unsupported editable project bundle version")
        revision = manifest.get("revision", 0)
        if type(revision) is not int or revision < 0:
            raise ProjectBundleError("Bundle revision must be a non-negative integer")
        if expected_project_id and manifest.get("project_id") != expected_project_id:
            raise ProjectBundleError("Project bundle identity does not match its filename")
        return manifest, names, info.file_size

    def read_project_metadata(self, project_id: str) -> dict[str, Any] | None:
        """Verify and read project.json from a single committed archive handle."""
        metadata = self.read_committed_json(project_id, "project.json")
        if metadata is not None and metadata.get("id") != project_id:
            raise ProjectBundleError("Project metadata identity does not match its filename")
        return metadata

    def read_committed_json(self, project_id: str, member_name: str) -> dict[str, Any] | None:
        """Read a bounded JSON object and check it against the same archive's manifest."""
        if not _PROJECT_ID_PATTERN.fullmatch(project_id) or project_id.endswith("."):
            return None
        self._validate_member_path(member_name)
        path = self.bundle_path(project_id)
        try:
            with ExitStack() as stack:
                stream = stack.enter_context(path.open("rb"))
                if os.fstat(stream.fileno()).st_size > MAX_BUNDLE_BYTES:
                    raise ProjectBundleError("Project bundle exceeds the 10 MiB size limit")
                archive = stack.enter_context(zipfile.ZipFile(stream))
                manifest, names, manifest_size = self._verified_header(archive, project_id)
                declared = manifest.get("files")
                if not isinstance(declared, dict) or (member_name in names) != (member_name in declared):
                    raise ProjectBundleError(f"Bundle manifest disagrees with {member_name}")
                if member_name not in declared:
                    return None
                member = archive.getinfo(member_name)
                if member.file_size + manifest_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                    raise ProjectBundleCapacityError(f"{member_name} exceeds the extracted bundle size limit")
                info = declared[member_name]
                size = info.get("size") if isinstance(info, dict) else None
                if type(size) is not int or size != member.file_size:
                    raise ProjectBundleError(f"Size mismatch for {member_name}")
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise ProjectBundleError(f"Symbolic links are not allowed in bundles: {member_name}")
                payload = archive.read(member)
                if hashlib.sha256(payload).hexdigest() != info.get("sha256"):
                    raise ProjectBundleError(f"Checksum mismatch for {member_name}")
                metadata = json.loads(payload)
                if not isinstance(metadata, dict):
                    raise ProjectBundleError(f"{member_name} must contain a JSON object")
                return metadata
        except FileNotFoundError:
            return None
        except ProjectBundleError:
            raise
        except (zipfile.BadZipFile, ValueError, KeyError, OSError, TypeError) as exc:
            raise ProjectBundleError(f"Unreadable {member_name} in {path.name}: {exc}") from exc

    @staticmethod
    def _ensure_lossless_legacy_upgrade(manifest: dict[str, Any], reason: str) -> None:
        if manifest.get("schema_version") != "1.0.0" or reason == "legacy_schema_migrated":
            return
        excluded = sorted(
            name for name in manifest.get("files", {}) if not is_trackable_bundle_path(PurePosixPath(name))
        )
        if excluded:
            raise ProjectBundleError(
                "The current layout cannot preserve every legacy file. Run migrate-legacy-bundle first. "
                f"Examples: {', '.join(excluded[:5])}"
            )

    def migrate_legacy_bundle(self, project_id: str) -> dict[str, Any]:
        """Migrate a verified schema-1.0 bundle while retaining legacy assets."""
        registry = get_lock_registry(self.base_dir / ".locks")
        with registry.write_lock(project_id, "legacy_schema_migrated"):
            bundle = self.bundle_path(project_id)
            manifest = self.verify(bundle, expected_project_id=project_id)
            if manifest.get("schema_version") != "1.0.0":
                raise ProjectBundleError("Only schema 1.0.0 project bundles require migration")
            with tempfile.TemporaryDirectory(dir=self.temp_root, prefix="legacy-bundle-") as directory:
                staging = Path(directory) / "staging"
                self._extract_verified_to(bundle, project_id, staging)
                moved: list[dict[str, str]] = []
                for source in sorted(staging.rglob("*")):
                    if not source.is_file():
                        continue
                    relative = source.relative_to(staging)
                    if relative == Path("project.json") or relative.parts[0] == "legacy":
                        continue
                    portable_name = is_trackable_bundle_path(PurePosixPath(relative.as_posix()))
                    if portable_name and not find_absolute_path_records(source):
                        continue
                    destination = staging / "legacy" / relative
                    while destination.exists():
                        destination = destination.with_name(f"preserved-{destination.name}")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    source.replace(destination)
                    moved.append({"from": relative.as_posix(), "to": destination.relative_to(staging).as_posix()})
                report = {"schema_from": "1.0.0", "schema_to": BUNDLE_SCHEMA_VERSION, "moved_files": moved}
                report_path = staging / "legacy" / "MIGRATION.json"
                while report_path.exists():
                    report_path = report_path.with_name(f"migration-{report_path.name}")
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
                saved = self.save_from_staging(project_id, staging, reason="legacy_schema_migrated")
                return {
                    "migrated_files": moved,
                    "report_path": str(self.workspace_path(project_id) / "legacy" / report_path.name),
                    "manifest": saved,
                }

    def list_versions(self, project_id: str) -> list[dict[str, Any]]:
        """List verified retained bundles, newest revision first."""
        versions = []
        seen_revisions = set()
        current = self.bundle_path(project_id)
        candidates = [current] if current.exists() else []
        version_dir = self.version_root / project_id
        candidates.extend(
            path
            for path in version_dir.glob(f"*{BUNDLE_SUFFIX}")
            if not is_macos_metadata_path(path.name)
        )
        for path in candidates:
            try:
                manifest = self.verify(path, expected_project_id=project_id)
            except ProjectBundleError:
                continue
            revision = int(manifest.get("revision", 0))
            if revision in seen_revisions:
                continue
            seen_revisions.add(revision)
            saved_at = manifest.get("saved_at", "")
            versions.append(
                {
                    "revision": revision,
                    "saved_at": saved_at,
                    "reason": manifest.get("reason", ""),
                    "current": path == current,
                    "path": str(path.resolve()),
                    "label": self._read_revision_label(project_id, revision, saved_at),
                }
            )
        return sorted(versions, key=lambda item: item["revision"], reverse=True)

    def _revision_label_path(self, project_id: str, revision: int) -> Path:
        return self.version_root / project_id / f"revision-{revision:08d}.label.json"

    def _read_revision_label(self, project_id: str, revision: int, saved_at: str) -> str | None:
        path = self._revision_label_path(project_id, revision)
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(metadata, dict) and metadata.get("saved_at") == saved_at:
            label = metadata.get("label")
            if isinstance(label, str):
                return label
        return None

    def set_revision_label(self, project_id: str, revision: int, label: str | None) -> dict[str, Any] | None:
        """Store the display name alongside the revision history under the project lease."""
        entry = next((entry for entry in self.list_versions(project_id) if entry["revision"] == revision), None)
        if entry is None:
            return None
        path = self._revision_label_path(project_id, revision)
        if label is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            temporary = Path(temporary_name)
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump({"saved_at": entry["saved_at"], "label": label}, stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return {**entry, "label": label}

    def restore(self, project_id: str, revision: int) -> dict[str, Any]:
        """Restore a retained full bundle as a new canonical revision."""
        candidate = self.version_root / project_id / f"revision-{revision:08d}{BUNDLE_SUFFIX}"
        if not candidate.is_file():
            raise ProjectBundleError(f"Retained project revision not found: {revision}")
        reason = f"restored_revision_{revision}"
        registry = get_lock_registry(self.base_dir / ".locks")
        with registry.write_lock(project_id, reason):
            with tempfile.TemporaryDirectory(dir=self.temp_root, prefix="restore-") as directory:
                staging = Path(directory) / "workspace"
                self._extract_verified_to(candidate, project_id, staging)
                return self.save_from_staging(project_id, staging, reason=reason, restore_unreadable=True)

    def extract_retained_to(
        self, project_id: str, revision: int, target_dir: Path
    ) -> None:
        """Extract a retained version to *target_dir* instead of the workspace.

        This is the transactional variant of :meth:`restore` — the caller is
        responsible for bundling *target_dir* via :meth:`save_from_staging`.
        The *target_dir* is cleared before extraction.
        """
        candidate = self.version_root / project_id / f"revision-{revision:08d}{BUNDLE_SUFFIX}"
        if not candidate.is_file():
            raise ProjectBundleError(f"Retained project revision not found: {revision}")
        self._extract_verified_to(candidate, project_id, target_dir)

    def extract_committed_to(self, project_id: str, target_dir: Path) -> dict[str, Any]:
        """Pin one atomically published bundle and extract it away from the workspace."""
        with self._pin_committed(project_id) as pinned:
            return self._extract_verified_to(pinned, project_id, target_dir)

    def read_committed_execution_jobs(self, project_id: str) -> dict[str, bytes]:
        """Read formal receipts without materializing a disposable workspace."""
        bundle = self.bundle_path(project_id)
        try:
            if bundle.stat().st_size > MAX_BUNDLE_BYTES:
                raise ProjectBundleError("Project bundle exceeds the 10 MiB size limit")
            with zipfile.ZipFile(bundle) as header:
                if not self._execution_job_members(header.namelist()):
                    return {}
            with self._pin_committed(project_id) as pinned:
                self.verify(pinned, expected_project_id=project_id)
                with zipfile.ZipFile(pinned) as archive:
                    members = self._execution_job_members(archive.namelist())
                    return {attempt_id: archive.read(member) for attempt_id, member in members.items()}
        except (zipfile.BadZipFile, OSError) as exc:
            raise ProjectBundleError(f"Execution jobs could not be read from {bundle.name}: {exc}") from exc

    @staticmethod
    def _execution_job_members(names: list[str]) -> dict[str, str]:
        jobs: dict[str, str] = {}
        for name in names:
            parts = name.split("/")
            if len(parts) == 4 and parts[:2] == ["outputs", "attempts"] and parts[-1] == "job.json":
                jobs[parts[2]] = name
        return jobs

    @contextmanager
    def _pin_committed(self, project_id: str) -> Iterator[Path]:
        with tempfile.TemporaryDirectory(dir=self.temp_root, prefix="committed-read-") as directory:
            pinned = Path(directory) / self.bundle_path(project_id).name
            shutil.copyfile(self.bundle_path(project_id), pinned)
            yield pinned

    def _extract_verified_to(self, candidate: Path, project_id: str, target_dir: Path) -> dict[str, Any]:
        manifest = self.verify(candidate, expected_project_id=project_id)
        # Clear target before extracting
        if target_dir.exists():
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=False)
        with zipfile.ZipFile(candidate, "r") as archive:
            for name in archive.namelist():
                if name == BUNDLE_MANIFEST:
                    continue
                self._validate_member_path(name)
                dest = target_dir / PurePosixPath(name)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(name) as source, dest.open("wb") as destination:
                    shutil.copyfileobj(source, destination)
        return manifest

    def read_manifest(self, bundle_path: Path) -> dict[str, Any]:
        try:
            with zipfile.ZipFile(bundle_path, "r") as archive:
                member = archive.getinfo(BUNDLE_MANIFEST)
                if member.file_size > MAX_BUNDLE_MANIFEST_BYTES:
                    raise ProjectBundleCapacityError("Bundle manifest exceeds the header size limit")
                result = json.loads(archive.read(member))
                if not isinstance(result, dict):
                    raise ProjectBundleError("Project bundle manifest must be an object")
                return result
        except (zipfile.BadZipFile, json.JSONDecodeError, KeyError, OSError) as exc:
            raise ProjectBundleError(f"Cannot read project bundle manifest: {exc}") from exc

    def read_current_revision(self, project_id: str) -> int:
        """Return the revision number of the current bundle without full verification."""
        bundle = self.bundle_path(project_id)
        if not bundle.exists():
            return 0
        try:
            manifest = self.read_manifest(bundle)
            revision = manifest.get("revision")
            return revision if type(revision) is int and revision >= 0 else 0
        except (ProjectBundleError, TypeError, ValueError):
            return 0

    def save_from_staging(
        self,
        project_id: str,
        staging_dir: Path,
        *,
        reason: str,
        keep_previous: bool = True,
        restore_unreadable: bool = False,
    ) -> dict[str, Any]:
        """Create a bundle from *staging_dir* and atomically replace the workspace.

        This is the transactional variant of :meth:`save`.  It expects
        *staging_dir* to contain a complete, valid project tree (including
        ``project.json``).  On success the staging directory is moved into the
        workspace location.
        """
        metadata_path = staging_dir / "project.json"
        if not metadata_path.is_file():
            raise ProjectBundleError(f"Staging directory has no project.json: {project_id}")

        bundle = self.bundle_path(project_id)
        previous_manifest: dict[str, Any] = {}
        bundle_was_valid = False
        if bundle.exists():
            try:
                previous_manifest = self.verify(bundle, expected_project_id=project_id)
                bundle_was_valid = True
            except ProjectBundleError:
                if not restore_unreadable:
                    raise
                self._retain_corrupt(project_id, bundle)
                previous_manifest = {"revision": self._highest_retained_revision(project_id)}

        self._ensure_lossless_legacy_upgrade(previous_manifest, reason)
        revision = int(previous_manifest.get("revision", 0)) + 1
        saved_at = datetime.now(timezone.utc).isoformat()

        temp_fd, temp_name = tempfile.mkstemp(
            prefix=f"{project_id}-",
            suffix=f"{BUNDLE_SUFFIX}.tmp",
            dir=self.temp_root,
        )
        os.close(temp_fd)
        temp_path = Path(temp_name)

        try:
            remove_macos_metadata_paths(staging_dir)
            file_manifest: dict[str, dict[str, Any]] = {}
            with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for source in self._iter_bundle_files(staging_dir):
                    relative = source.relative_to(staging_dir).as_posix()
                    digest = hashlib.sha256()
                    size = 0
                    with source.open("rb") as inp, archive.open(relative, "w") as out:
                        while chunk := inp.read(1024 * 1024):
                            out.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                    file_manifest[relative] = {"sha256": digest.hexdigest(), "size": size}
                manifest = {
                    "schema_version": BUNDLE_SCHEMA_VERSION,
                    "project_id": project_id,
                    "revision": revision,
                    "saved_at": saved_at,
                    "reason": reason,
                    "project_metadata": _project_list_metadata(metadata_path.read_bytes()),
                    "files": file_manifest,
                }
                archive.writestr(BUNDLE_MANIFEST, json.dumps(manifest, indent=2))

            compressed_size = temp_path.stat().st_size
            if compressed_size > MAX_BUNDLE_BYTES:
                raise ProjectBundleCapacityError("Project bundle exceeds the 10 MiB size limit")

            uncompressed_size = sum(int(f.get("size", 0)) for f in file_manifest.values())
            if compressed_size > 0 and uncompressed_size / compressed_size > MAX_COMPRESSION_RATIO:
                raise ProjectBundleError(
                    f"Compression ratio {uncompressed_size / compressed_size:.0f}:1 exceeds the "
                    f"{MAX_COMPRESSION_RATIO}:1 limit (possible zip bomb)"
                )

            self.verify(temp_path, expected_project_id=project_id)

            # fsync the temporary file to ensure durability (best-effort on Windows)
            try:
                with open(temp_path, "rb") as f:
                    os.fsync(f.fileno())
            except OSError:
                pass

            if keep_previous and bundle.exists() and bundle_was_valid:
                self._retain_previous(project_id, bundle, previous_manifest)

            # Rename the old workspace out of the way. Moving into an existing
            # directory would nest staging and expose the old metadata as current.
            workspace = self.workspace_path(project_id)
            with tempfile.TemporaryDirectory(dir=self.temp_root, ignore_cleanup_errors=True) as retired:
                previous = Path(retired) / "previous"
                if workspace.exists():
                    workspace.rename(previous)
                try:
                    staging_dir.rename(workspace)
                    try:
                        os.replace(temp_path, bundle)
                    except BaseException:
                        workspace.rename(staging_dir)
                        raise
                except BaseException:
                    if previous.exists():
                        previous.rename(workspace)
                    raise

            # fsync the parent directory to ensure the replace is durable
            parent_dir = bundle.parent
            try:
                dir_fd = os.open(parent_dir, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                # Some systems don't support fsync on directories
                pass

            self._post_commit_cleanup(project_id)
            return manifest
        finally:
            temp_path.unlink(missing_ok=True)

    def _post_commit_cleanup(self, project_id: str) -> None:
        # Other transactions may rename their staging trees at any moment.
        # Only descend into the project protected by this writer's lock.
        for clean, directory in (
            (remove_macos_metadata_paths, self.workspace_path(project_id)),
            (remove_macos_metadata_paths, self.version_root / project_id),
            (remove_macos_metadata_entries, self.base_dir),
        ):
            try:
                clean(directory)
            except OSError:
                logger.warning("Post-commit metadata cleanup failed for %s", project_id, exc_info=True)
        try:
            self._prune_versions(project_id)
        except OSError:
            logger.warning("Post-commit version pruning failed for %s", project_id, exc_info=True)

    def _retain_previous(
        self,
        project_id: str,
        bundle: Path,
        previous_manifest: dict[str, Any],
    ) -> None:
        revision = int(previous_manifest.get("revision", 0))
        if revision <= 0:
            return
        version_dir = self.version_root / project_id
        version_dir.mkdir(parents=True, exist_ok=True)
        destination = version_dir / f"revision-{revision:08d}{BUNDLE_SUFFIX}"
        if not destination.exists():
            shutil.copy2(bundle, destination)

    @staticmethod
    def _compute_file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as f:
            while chunk := f.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def _prune_versions(self, project_id: str) -> None:
        if self.retained_versions < 0:
            return
        versions = sorted(
            path
            for path in (self.version_root / project_id).glob(f"*{BUNDLE_SUFFIX}")
            if not is_macos_metadata_path(path.name) and not path.name.startswith("corrupt-")
        )
        for obsolete in versions[: max(0, len(versions) - self.retained_versions)]:
            obsolete.unlink(missing_ok=True)
            try:
                obsolete.with_suffix(".label.json").unlink(missing_ok=True)
            except OSError:
                logger.warning("Failed to remove the label for %s", obsolete, exc_info=True)

    def _retain_corrupt(self, project_id: str, bundle: Path) -> None:
        version_dir = self.version_root / project_id
        version_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        shutil.copy2(bundle, version_dir / f"corrupt-{timestamp}{BUNDLE_SUFFIX}")

    def _highest_retained_revision(self, project_id: str) -> int:
        revisions = []
        for path in (self.version_root / project_id).glob(f"revision-*{BUNDLE_SUFFIX}"):
            try:
                revisions.append(int(path.name.removeprefix("revision-").removesuffix(BUNDLE_SUFFIX)))
            except ValueError:
                continue
        return max(revisions, default=0)

    @staticmethod
    def _iter_bundle_files(workspace: Path):
        total_size = 0
        file_count = 0

        def scan(directory: Path) -> Iterator[tuple[Path, int]]:
            # rglob may silently skip directories it cannot read.
            try:
                entries = sorted(directory.iterdir())
            except OSError as exc:
                raise ProjectBundleError(f"Cannot list bundle directory {directory}: {exc}") from exc
            for entry in entries:
                if is_macos_metadata_path(entry.name) or entry.name == ".git":
                    continue
                try:
                    info = entry.lstat()
                except OSError as exc:
                    raise ProjectBundleError(f"Cannot inspect bundle member {entry}: {exc}") from exc
                if stat.S_ISLNK(info.st_mode):
                    raise ProjectBundleError(f"Managed project contains a symbolic link: {entry}")
                if stat.S_ISDIR(info.st_mode):
                    yield from scan(entry)
                elif stat.S_ISREG(info.st_mode):
                    yield entry, info.st_size
                else:
                    raise ProjectBundleError(f"Unsupported project file type: {entry}")

        for path, member_size in scan(workspace):
            relative_posix = PurePosixPath(path.relative_to(workspace).as_posix())
            if not is_trackable_bundle_path(relative_posix):
                continue
            findings = find_absolute_path_records(path) if relative_posix.parts[0] != "legacy" else []
            if findings:
                raise ProjectBundleError(
                    f"Machine-local absolute path in {relative_posix.as_posix()}: {findings[0]}"
                )
            if member_size > MAX_MEMBER_BYTES:
                raise ProjectBundleCapacityError(
                    f"Single file exceeds the 8 MiB per-member limit: {relative_posix.as_posix()} ({member_size} bytes)"
                )
            file_count += 1
            if file_count > MAX_BUNDLE_FILES:
                raise ProjectBundleCapacityError("Project bundle contains too many files")
            total_size += member_size
            if total_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                raise ProjectBundleCapacityError("Project bundle exceeds the 10 MiB extracted-size limit")
            yield path

    @staticmethod
    def _validate_member_path(name: str) -> None:
        if not name or "\\" in name or name.startswith(("/", "~/", "//")):
            raise ProjectBundleError(f"Unsafe path in project bundle: {name!r}")
        if len(name) >= 3 and name[0].isalpha() and name[1:3] in {":/", ":\\"}:
            raise ProjectBundleError(f"Unsafe path in project bundle: {name!r}")
        if any(part in {"", ".", ".."} for part in name.split("/")):
            raise ProjectBundleError(f"Unsafe path in project bundle: {name!r}")
        path = PurePosixPath(name)
        if is_macos_metadata_path(path):
            raise ProjectBundleError(f"macOS metadata file is not allowed in project bundle: {name!r}")

    @staticmethod
    def _verify_history_integrity(archive: zipfile.ZipFile, names: list[str]) -> None:
        """Validate history graph integrity if history files are present.

        Checks:
        - state.json is valid JSON with head and refs
        - HEAD commit exists
        - All branch refs point to existing commits
        - Each commit's parent(s) and design_object_id exist
        """
        state_path = "history/state.json"
        if state_path not in names:
            return  # no history — nothing to check
        from fnirs_flow.history.canonical import compute_commit_id, compute_object_id
        from fnirs_flow.history.models import DesignCommit, HistoryState

        try:
            state = HistoryState.model_validate_json(archive.read(state_path))
        except (ValueError, KeyError) as exc:
            raise ProjectBundleError(f"Corrupt history state.json: {exc}") from exc

        members = set(names)

        def _commit_path(cid: str) -> str:
            return f"history/commits/{cid[:2]}/{cid[2:]}.json"

        head = state.head
        refs = state.refs.heads
        if head.commit_id and _commit_path(head.commit_id) not in members:
            raise ProjectBundleError(f"History HEAD commit missing: {head.commit_id[:16]}")
        for branch, cid in refs.items():
            if _commit_path(cid) not in members:
                raise ProjectBundleError(f"Branch {branch!r} points to missing commit: {cid[:16]}")

        # A detached HEAD can be the only remaining reference to a design.
        pending = set(refs.values()) | ({head.commit_id} if head.commit_id else set())
        visited: set[str] = set()
        checked_objects: set[str] = set()
        while pending:
            cid = pending.pop()
            visited.add(cid)
            try:
                data = json.loads(archive.read(_commit_path(cid)))
                commit = DesignCommit.model_validate(data)
                for parent_id in commit.parents:
                    if _commit_path(parent_id) not in members:
                        raise ProjectBundleError(f"Parent commit missing: {parent_id[:16]}")
                    if parent_id not in visited:
                        pending.add(parent_id)
                obj_id = commit.design_object_id
                obj_path = f"history/objects/{obj_id[:2]}/{obj_id[2:]}.json"
                if obj_path not in members:
                    raise ProjectBundleError(f"Design object missing: {obj_id[:16]}")
                payload = {k: v for k, v in data.items() if k != "commit_id"}
                if commit.commit_id != cid or compute_commit_id(payload) != cid:
                    raise ProjectBundleError(f"Commit content mismatch: {cid[:16]}")
                if obj_id not in checked_objects:
                    if compute_object_id(json.loads(archive.read(obj_path))) != obj_id:
                        raise ProjectBundleError(f"Design object content mismatch: {obj_id[:16]}")
                    checked_objects.add(obj_id)
            except (ValueError, KeyError, TypeError) as exc:
                raise ProjectBundleError(f"Corrupt commit {cid[:16]}: {exc}") from exc
        if head.mode == "branch" and (not head.branch or refs.get(head.branch) != head.commit_id):
            raise ProjectBundleError("History HEAD does not match the current branch")
