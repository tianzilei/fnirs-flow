"""Package verifier: validates .fnirsflow.zip packages for completeness and integrity."""

from __future__ import annotations

import hashlib
import json
import stat
import zipfile
from pathlib import Path

from pydantic import BaseModel, Field

from fnirs_flow.execution.method_files import METHODS_FILE, PROCESSED_MANIFEST, PROCESSED_METHODS_FILE, REPORT_MEMBERS
from fnirs_flow.exporters.package_policy import (
    ABSOLUTE_MAX_PACKAGE_BYTES,
    is_safe_member_path,
    required_package_files,
    validate_archive_size,
    validate_export_profile,
)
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
                manifest_data = validate_archive_size(
                    zf, package_path.stat().st_size, allow_large_package=allow_large_package,
                )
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
            if manifest_data is None:
                result.valid = False
                result.errors.append("No manifest.json found in package")
                return result

            # Check schema version
            result.schema_version = manifest_data.get("schema_version", "")
            if not result.schema_version:
                result.warnings.append("No schema_version in manifest")

            # Check profile
            profile = manifest_data.get("profile", "")
            result.profile = profile
            if profile:
                validate_export_profile(profile)
            if expected_profile and profile != expected_profile:
                result.warnings.append(f"Profile mismatch: expected {expected_profile}, got {profile}")

            # Check required files based on profile
            required_files = required_package_files(profile)
            manifest_files = manifest_data.get("files", {})
            archive_files = {info.filename for info in zf.infolist() if not info.is_dir()}

            for req_file in required_files:
                result.checked_files.append(req_file)
                if req_file not in manifest_files:
                    result.missing_files.append(req_file)

            # The manifest cannot checksum itself. Every remaining declared
            # file must exist and be verifiable, including optional outputs.
            for file_path, file_info in manifest_files.items():
                if file_path not in archive_files:
                    result.missing_files.append(file_path)
                elif file_path != "manifest.json":
                    expected = file_info.get("sha256")
                    if not expected or _compute_file_hash(zf, file_path) != expected:
                        result.checksum_mismatches.append(file_path)

            unexpected = archive_files - manifest_files.keys() - {"manifest.json"}
            if unexpected:
                result.errors.append(f"Unexpected files in archive: {sorted(unexpected)}")
            excluded = {item["name"] for item in manifest_data.get("excluded_members", [])}
            if excluded & archive_files:
                result.errors.append(f"Excluded files present in archive: {sorted(excluded & archive_files)}")

            if profile in {"reproducibility_package", "reviewer_package"} and "artifact_manifest.json" in archive_files:
                artifact_manifest = json.loads(zf.read("artifact_manifest.json"))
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
            if result.errors or result.missing_files or result.checksum_mismatches:
                result.valid = False

    except zipfile.BadZipFile:
        result.valid = False
        result.errors.append(f"Invalid zip file: {package_path}")
    except Exception as e:
        result.valid = False
        result.errors.append(f"Verification error: {e}")

    return result


def _validate_archive_bounds(zf: zipfile.ZipFile, result: VerificationResult) -> bool:
    infos = zf.infolist()
    for info in infos:
        if not is_safe_member_path(info.filename):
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
