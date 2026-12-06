"""Shared, bounded size-policy handling for package export, verification and import."""

from __future__ import annotations

import json
import zipfile
from dataclasses import asdict, dataclass
from typing import Any

MAX_PACKAGE_BYTES = 10 * 1024**2
MAX_UNCOMPRESSED_BYTES = MAX_PACKAGE_BYTES
MAX_MEMBER_BYTES = 8 * 1024**2
ABSOLUTE_MAX_PACKAGE_BYTES = 8 * 1024**3
MAX_PACKAGE_FILES = 5_000
MAX_COMPRESSION_RATIO = 1_000
MAX_MANIFEST_BYTES = 1024**2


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
        manifest = json.loads(content)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"Invalid manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("manifest.json must be an object")
    return manifest


def _declared_size_policy(manifest: dict[str, Any] | None) -> tuple[SizePolicy, bool]:
    if manifest is None or "size_policy" not in manifest:
        return SizePolicy(), False
    values = manifest.get("size_policy")
    if not isinstance(values, dict):
        raise ValueError("Invalid declared size policy: size_policy must be an object")
    defaults = SizePolicy().to_dict()
    return SizePolicy(**{key: values.get(key, value) for key, value in defaults.items()}), True


def _restrict_to_local_limits(declared: SizePolicy) -> SizePolicy:
    """Cap a package-declared policy with the local defaults field by field."""
    local = SizePolicy()
    return SizePolicy(
        max_package_bytes=min(local.max_package_bytes, declared.max_package_bytes),
        max_member_bytes=min(local.max_member_bytes, declared.max_member_bytes),
        max_uncompressed_bytes=min(local.max_uncompressed_bytes, declared.max_uncompressed_bytes),
    )


def _resolve_size_policy(
    declared_policy: SizePolicy,
    declared: bool,
    *,
    trusted: bool,
    allow_large_package: bool,
) -> tuple[SizePolicy, dict[str, str]]:
    """Return the effective policy and, per field, whether it came from the package.

    Only a trusted writer or an explicit opt-in may use limits declared inside
    the archive.  Otherwise each field is capped by the local default, while a
    stricter declared field is still honored.
    """
    local = SizePolicy()
    fields = tuple(local.to_dict())
    if not declared:
        return local, {field: "default" for field in fields}
    if trusted or allow_large_package:
        return declared_policy, {field: "declared" for field in fields}
    effective = _restrict_to_local_limits(declared_policy)
    sources: dict[str, str] = {}
    for field in fields:
        sources[field] = "declared" if getattr(effective, field) == getattr(declared_policy, field) else "local"
    return effective, sources


def _label_for(source: str) -> str:
    return "local untrusted-package size policy" if source == "local" else f"{source} size policy"


def _local_limit_hint() -> str:
    return (
        " A package manifest cannot raise the local size limits. Re-run with "
        "allow_large_package=True only after verifying that the package source is trusted."
    )


def validate_archive_size(
    zf: zipfile.ZipFile,
    package_size: int,
    *,
    trusted: bool = False,
    allow_large_package: bool = False,
) -> None:
    """Enforce absolute bounds before reading the manifest, then its size policy.

    The manifest travels with the package and is therefore untrusted for imports
    and verification: a self-declared ``size_policy`` must never raise the local
    default limits on its own.  ``trusted=True`` is reserved for packages this
    process is writing (the exporter's post-write self-check).  Callers that
    deliberately import an archive exported with larger limits must opt in with
    ``allow_large_package=True``; even then the absolute 8 GiB bounds still
    apply.  When a declared policy is stricter than the local defaults it is
    always honored.
    """
    infos = zf.infolist()
    names = [info.filename for info in infos]
    if package_size > ABSOLUTE_MAX_PACKAGE_BYTES:
        raise ValueError("Package exceeds the absolute limit of 8 GiB")
    if len(names) > MAX_PACKAGE_FILES:
        raise ValueError("Package contains too many files")
    if len(names) != len(set(names)):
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
    declared_policy, declared = _declared_size_policy(manifest)
    policy, sources = _resolve_size_policy(
        declared_policy,
        declared,
        trusted=trusted,
        allow_large_package=allow_large_package,
    )

    if package_size > policy.max_package_bytes:
        label = _label_for(sources["max_package_bytes"])
        hint = _local_limit_hint() if sources["max_package_bytes"] == "local" else ""
        raise ValueError(
            f"Package exceeds the {label}: max_package_bytes={policy.max_package_bytes} "
            f"({policy.max_package_bytes / 1024**2:g} MiB).{hint}"
        )
    if total > policy.max_uncompressed_bytes:
        label = _label_for(sources["max_uncompressed_bytes"])
        hint = _local_limit_hint() if sources["max_uncompressed_bytes"] == "local" else ""
        raise ValueError(
            f"Package exceeds the {label}: max_uncompressed_bytes={policy.max_uncompressed_bytes} "
            f"({policy.max_uncompressed_bytes / 1024**2:g} MiB extracted-size limit).{hint}"
        )
    for info in infos:
        if info.file_size > policy.max_member_bytes:
            label = _label_for(sources["max_member_bytes"])
            hint = _local_limit_hint() if sources["max_member_bytes"] == "local" else ""
            raise ValueError(
                f"Package member exceeds the {label}: {info.filename}; "
                f"max_member_bytes={policy.max_member_bytes} ({policy.max_member_bytes / 1024**2:g} MiB).{hint}"
            )
