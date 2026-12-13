"""Package verifier: validates .fnirsflow.zip packages for completeness and integrity."""

from __future__ import annotations

import hashlib
import json
import stat
import zipfile
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from fnirs_flow.execution.method_files import METHODS_FILE, PROCESSED_MANIFEST, PROCESSED_METHODS_FILE, REPORT_MEMBERS
from fnirs_flow.exporters.package_policy import (
    ABSOLUTE_MAX_PACKAGE_BYTES,
    MAX_MANIFEST_BYTES,
    required_package_files,
    validate_archive_size,
)
from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path
from fnirs_flow.infrastructure.portability import (
    find_archive_absolute_path_records,
    format_archive_portability_error,
    is_checksummed_atom_output,
)


class VerificationResult(BaseModel):
    """Result of package verification."""

    valid: bool = True
    profile: str = ""
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checked_files: list[str] = Field(default_factory=list)
    missing_files: list[str] = Field(default_factory=list)
    checksum_mismatches: list[str] = Field(default_factory=list)
    schema_version: str = ""


def verify_package(
    package_path: str | Path, expected_profile: str | None = None, *, allow_large_package: bool = False,
) -> VerificationResult:
    """Verify a .fnirsflow.zip package.

    Args:
        package_path: Path to the .fnirsflow.zip file
        expected_profile: Expected package profile (optional)

    Returns:
        VerificationResult with verification details
    """
    result = VerificationResult()
    package_path = Path(package_path)

    if not package_path.exists():
        result.valid = False
        result.errors.append(f"Package file not found: {package_path}")
        return result

    if package_path.suffix != ".zip":
        result.valid = False
        result.errors.append(f"Package must be a .zip file: {package_path}")
        return result

    if package_path.stat().st_size > ABSOLUTE_MAX_PACKAGE_BYTES:
        result.valid = False
        result.errors.append("Package exceeds the absolute limit of 8 GiB")
        return result

    try:
        with zipfile.ZipFile(package_path, "r") as zf:
            try:
                validate_archive_size(zf, package_path.stat().st_size, allow_large_package=allow_large_package)
            except ValueError as exc:
                result.valid = False
                result.errors.append(str(exc))
                return result
            if not _validate_archive_bounds(zf, result):
                result.valid = False
                return result
            path_findings = find_archive_absolute_path_records(zf)
            if path_findings:
                result.valid = False
                result.errors.append(format_archive_portability_error(path_findings))
                return result
            # Check for manifest (exact match for "manifest.json")
            manifest_path = None
            for name in zf.namelist():
                if name == "manifest.json":
                    manifest_path = name
                    break

            if manifest_path is None:
                result.valid = False
                result.errors.append("No manifest.json found in package")
                return result

            # Read and validate manifest
            try:
                manifest_info = zf.getinfo(manifest_path)
                if manifest_info.file_size > MAX_MANIFEST_BYTES:
                    result.valid = False
                    result.errors.append("manifest.json exceeds the 1 MiB size limit")
                    return result
                manifest_data = json.loads(zf.read(manifest_info))
            except json.JSONDecodeError as e:
                result.valid = False
                result.errors.append(f"Invalid manifest.json: {e}")
                return result

            # Check schema version
            result.schema_version = manifest_data.get("schema_version", "")
            if not result.schema_version:
                result.warnings.append("No schema_version in manifest")

            # Check profile
            profile = manifest_data.get("profile", "")
            result.profile = profile
            if expected_profile and profile != expected_profile:
                result.warnings.append(f"Profile mismatch: expected {expected_profile}, got {profile}")

            # Check required files based on profile
            required_files = required_package_files(profile)
            manifest_files = manifest_data.get("files", {})

            for req_file in required_files:
                result.checked_files.append(req_file)
                if req_file not in manifest_files:
                    result.missing_files.append(req_file)

            # Verify checksums
            for file_path, file_info in manifest_files.items():
                if file_path in zf.namelist():
                    expected_checksum = file_info.get("sha256", "")
                    if expected_checksum:
                        actual_checksum = _compute_file_hash(zf, file_path)
                        if actual_checksum != expected_checksum:
                            result.checksum_mismatches.append(file_path)
                elif file_path in required_files or file_path in REPORT_MEMBERS or file_path == "methods.txt":
                    # A manifest entry is not proof that the member exists.
                    if file_path not in result.missing_files:
                        result.missing_files.append(file_path)
                else:
                    result.warnings.append(f"File in manifest but not in archive: {file_path}")

            # Check for unexpected files
            archive_files = set(zf.namelist())
            manifest_file_set = set(manifest_files.keys())
            unexpected = archive_files - manifest_file_set - {manifest_path}
            if unexpected:
                result.warnings.append(f"Unexpected files in archive: {unexpected}")

            if profile in {"reproducibility_package", "reviewer_package"} and "artifact_manifest.json" in archive_files:
                artifact_manifest = json.loads(zf.read("artifact_manifest.json"))
                excluded = {member["name"] for member in manifest_data.get("excluded_members", [])}
                prefix = "project://outputs/"
                for artifact in artifact_manifest.get("artifacts", []):
                    uri = artifact.get("uri", "")
                    if not uri.startswith(prefix):
                        continue
                    member = uri.removeprefix(prefix)
                    if (not is_checksummed_atom_output(member) and member not in REPORT_MEMBERS) or member in excluded:
                        continue
                    if member not in archive_files or member not in manifest_files:
                        result.missing_files.append(member)
                    elif not artifact.get("sha256") or artifact["sha256"] != manifest_files[member].get("sha256"):
                        result.checksum_mismatches.append(member)

            excluded = {item["name"] for item in manifest_data.get("excluded_members", [])}
            for log, member in (("execution_summary.json", METHODS_FILE), (PROCESSED_MANIFEST, PROCESSED_METHODS_FILE)):
                if log not in archive_files or member in excluded:
                    continue
                data = json.loads(zf.read(log))
                if log == "execution_summary.json" and data.get("data_branch") == "vendor_processed_hb":
                    member = PROCESSED_METHODS_FILE
                    if member in excluded:
                        continue
                receipt = data.get("methods", {})
                digests = []
                if receipt.get("status") == "published":
                    digests.append(receipt.get("sha256"))
                if log == PROCESSED_MANIFEST and "methods.txt" in data.get("output_artifact_sha256", {}):
                    digests.append(data["output_artifact_sha256"]["methods.txt"])
                if digests:
                    if member not in archive_files or member not in manifest_files:
                        result.missing_files.append(member)
                    elif set(digests) != {manifest_files[member].get("sha256")}:
                        result.checksum_mismatches.append(member)

            # Update validity
            if result.missing_files or result.checksum_mismatches:
                result.valid = False

    except zipfile.BadZipFile:
        result.valid = False
        result.errors.append(f"Invalid zip file: {package_path}")
    except Exception as e:
        result.valid = False
        result.errors.append(f"Verification error: {e}")

    return result


def _is_safe_member_path(name: str) -> bool:
    if not name or "\\" in name or name.startswith(("/", "~/", "//")):
        return False
    if len(name) >= 3 and name[0].isalpha() and name[1:3] in {":/", ":\\"}:
        return False
    path = PurePosixPath(name.rstrip("/"))
    if is_macos_metadata_path(path):
        return False
    return (
        not path.is_absolute()
        and bool(path.parts)
        and not any(part in {"", ".", ".."} for part in path.parts)
    )


def _validate_archive_bounds(zf: zipfile.ZipFile, result: VerificationResult) -> bool:
    infos = zf.infolist()
    for info in infos:
        if not _is_safe_member_path(info.filename):
            result.errors.append(f"Unsafe zip entry: {info.filename}")
            return False
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            result.errors.append(f"Symbolic links are not allowed: {info.filename}")
            return False
    return True


def _compute_file_hash(zf: zipfile.ZipFile, file_path: str) -> str:
    """Compute SHA256 hash of a file in the zip archive."""
    try:
        digest = hashlib.sha256()
        with zf.open(file_path) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except Exception:
        return ""


def verify_and_print(
    package_path: str | Path, expected_profile: str | None = None, *, allow_large_package: bool = False,
) -> int:
    """Verify a package and print results. Returns 0 if valid, 1 otherwise."""
    result = verify_package(package_path, expected_profile, allow_large_package=allow_large_package)

    def ascii_text(value: object) -> str:
        return str(value).encode("ascii", errors="backslashreplace").decode("ascii")

    print(f"Package Verification: {'PASS' if result.valid else 'FAIL'}")
    print("=" * 60)

    if result.profile:
        print(f"Profile: {ascii_text(result.profile)}")
    if result.schema_version:
        print(f"Schema Version: {ascii_text(result.schema_version)}")

    if result.errors:
        print(f"\nErrors ({len(result.errors)}):")
        for error in result.errors:
            print(f"  [ERROR] {ascii_text(error)}")

    if result.missing_files:
        print(f"\nMissing Files ({len(result.missing_files)}):")
        for f in result.missing_files:
            print(f"  [MISSING] {ascii_text(f)}")

    if result.checksum_mismatches:
        print(f"\nChecksum Mismatches ({len(result.checksum_mismatches)}):")
        for f in result.checksum_mismatches:
            print(f"  [CHECKSUM] {ascii_text(f)}")

    if result.warnings:
        print(f"\nWarnings ({len(result.warnings)}):")
        for w in result.warnings:
            print(f"  [WARNING] {ascii_text(w)}")

    if result.checked_files:
        print(f"\nChecked Files: {len(result.checked_files)}")

    return 0 if result.valid else 1
