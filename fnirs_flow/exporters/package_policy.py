"""Shared policies for package export, verification and import."""

from __future__ import annotations

import json
import unicodedata
import zipfile
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import Any, NoReturn

from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path

MAX_PACKAGE_BYTES = 10 * 1024**2
MAX_UNCOMPRESSED_BYTES = MAX_PACKAGE_BYTES
MAX_MEMBER_BYTES = 8 * 1024**2
ABSOLUTE_MAX_PACKAGE_BYTES = 8 * 1024**3
MAX_PACKAGE_FILES = 5_000
MAX_COMPRESSION_RATIO = 1_000
MAX_MANIFEST_BYTES = 1024**2


# Old identifiers are input aliases only. Read existing ZIPs under their original manifest rules.
EXPORT_PROFILE = "reproducibility_package"
LEGACY_EXPORT_PROFILES = ("submission_package", "reviewer_package")


def validate_export_profile(profile_id: str) -> None:
    if profile_id != EXPORT_PROFILE and profile_id not in LEGACY_EXPORT_PROFILES:
        raise ValueError(f"Unsupported package profile: '{profile_id}'. Omit the profile to export a package.")


@dataclass(frozen=True)
class SizePolicy:
    max_package_bytes: int = MAX_PACKAGE_BYTES
    max_member_bytes: int = MAX_MEMBER_BYTES
    max_uncompressed_bytes: int = MAX_UNCOMPRESSED_BYTES

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    def __post_init__(self) -> None:
        for name, value in self.to_dict().items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"Invalid declared size policy: {name} must be a positive integer")
            if value > ABSOLUTE_MAX_PACKAGE_BYTES:
                raise ValueError(f"Declared size policy {name} exceeds the absolute limit of 8 GiB")


def is_safe_member_path(name: str) -> bool:
    """Require a single portable spelling before paths are normalized by pathlib."""
    if not name or "\\" in name or name.startswith(("/", "~/")):
        return False
    if len(name) >= 2 and name[0].isalpha() and name[1] == ":":
        return False
    parts = name.removesuffix("/").split("/")
    return not any(part in {"", ".", ".."} for part in parts) and not is_macos_metadata_path(PurePosixPath(name))


def _unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate field")
    return obj


def _invalid_constant(value: str) -> NoReturn:
    raise ValueError(f"invalid JSON number {value}")


def read_package_manifest(zf: zipfile.ZipFile) -> dict[str, Any] | None:
    """Read only a bounded manifest before trusting any declared limits."""
    if "manifest.json" not in zf.namelist():
        return None
    info = zf.getinfo("manifest.json")
    if info.file_size > MAX_MANIFEST_BYTES:
        raise ValueError("manifest.json exceeds the 1 MiB size limit")
    with zf.open(info) as stream:
        content = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest.json exceeds the 1 MiB size limit")
    try:
        manifest = json.loads(content, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"Invalid manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must be an object")
    return manifest


def validate_archive_size(
    zf: zipfile.ZipFile, package_size: int, *, allow_large_package: bool = False,
) -> dict[str, Any] | None:
    """Enforce absolute bounds before reading the manifest, then its size policy."""
    infos = zf.infolist()
    names = [info.filename for info in infos]
    if package_size > ABSOLUTE_MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds the absolute limit of 8 GiB")
    if len(names) > MAX_PACKAGE_FILES:
        raise ValueError("Package contains too many files")
    # Distinct entries must remain distinct on case-insensitive, Unicode-normalizing volumes.
    if len(names) != len({unicodedata.normalize("NFC", n.removesuffix("/")).casefold() for n in names}):
        raise ValueError("Package contains duplicate paths")
    total = 0
    for info in infos:
        total += info.file_size
        if info.file_size > ABSOLUTE_MAX_PACKAGE_BYTES or total > ABSOLUTE_MAX_PACKAGE_BYTES:
            raise ValueError("Package extracted size exceeds the absolute limit of 8 GiB")
        if info.file_size and info.compress_size == 0:
            raise ValueError(f"Package member has an invalid compressed size: {info.filename}")
        if info.compress_size and info.file_size / info.compress_size > MAX_COMPRESSION_RATIO:
            raise ValueError(f"Package member compression ratio is too high: {info.filename}")

    manifest = read_package_manifest(zf)
    declared = manifest is not None and "size_policy" in manifest
    values = (manifest or {}).get("size_policy", {})
    if not isinstance(values, dict):
        raise ValueError("Invalid declared size policy: size_policy must be an object")
    defaults = SizePolicy().to_dict()
    policy = SizePolicy(**{key: values.get(key, value) for key, value in defaults.items()})
    label = "declared size policy" if declared else "default size policy"
    if not allow_large_package and any(value > defaults[key] for key, value in policy.to_dict().items()):
        policy = SizePolicy(**{key: min(value, defaults[key]) for key, value in policy.to_dict().items()})
        label = "declared size policy capped by local limits (use --allow-large-package for a trusted package)"
    if package_size > policy.max_package_bytes:
        raise ValueError(
            f"Package exceeds the {label}: max_package_bytes={policy.max_package_bytes} "
            f"({policy.max_package_bytes / 1024**2:g} MiB)"
        )
    if total > policy.max_uncompressed_bytes:
        raise ValueError(
            f"Package exceeds the {label}: max_uncompressed_bytes={policy.max_uncompressed_bytes} "
            f"({policy.max_uncompressed_bytes / 1024**2:g} MiB extracted-size limit)"
        )
    for info in infos:
        if info.file_size > policy.max_member_bytes:
            raise ValueError(
                f"Package member exceeds the {label}: {info.filename}; "
                f"max_member_bytes={policy.max_member_bytes} ({policy.max_member_bytes / 1024**2:g} MiB)"
            )
    return manifest


def required_package_files(profile: str) -> list[str]:
    """Get required files for a package profile."""
    # Base required files
    required = [
        "plan.json",
        "manifest.json",
    ]

    # Profile-specific requirements
    if profile == "reproducibility_package":
        required.extend([
            "execution_dag.json",
            "adapter_manifest.json",
            "risk_register.json",
            "reproducibility_manifest.json",
        ])
    elif profile == "reviewer_package":
        required.extend([
            "execution_dag.json",
            "adapter_manifest.json",
            "risk_register.json",
            "reproducibility_manifest.json",
        ])
    elif profile == "submission_package":
        required.extend([
            "risk_register.json",
        ])

    return required
