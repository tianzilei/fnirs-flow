"""Publish and read portable, content-addressed run bundles."""

from __future__ import annotations

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_bundle import (
    BUNDLE_SUFFIX,
    MAX_BUNDLE_BYTES,
    ProjectBundleError,
    ProjectBundleManager,
)


def archive_path(directory: Path, digest: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ProjectBundleError("Invalid run archive SHA-256 digest")
    return directory / f"{digest}{BUNDLE_SUFFIX}"


def publish_run_archive(directory: Path, project_id: str, layout: Path) -> tuple[str, Path]:
    """Publish a verified editable-format bundle before its project can reference it."""
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".publishing-", dir=directory, ignore_cleanup_errors=True) as temporary:
        manager = ProjectBundleManager(Path(temporary), retained_versions=0)
        manager.save_from_staging(project_id, layout, reason="run_archive", keep_previous=False)
        bundle = manager.bundle_path(project_id)
        digest = sha256_file(bundle)
        destination = archive_path(directory, digest)
        bundle.replace(destination)
        try:
            descriptor = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass
    return digest, destination


def extract_run_archive(directory: Path, project_id: str, digest: str, target: Path) -> None:
    """Pin the archive while checking the referenced bytes and bundle manifest."""
    archive = archive_path(directory, digest)
    with TemporaryDirectory(prefix="fnirs-run-archive-") as temporary:
        manager = ProjectBundleManager(Path(temporary), retained_versions=0)
        pinned = manager.bundle_path(project_id)
        with archive.open("rb") as source, pinned.open("wb") as output:
            copied = 0
            while chunk := source.read(1024 * 1024):
                copied += len(chunk)
                if copied > MAX_BUNDLE_BYTES:
                    raise ProjectBundleError("Run archive exceeds the editable bundle size limit")
                output.write(chunk)
        if sha256_file(pinned) != digest:
            raise ProjectBundleError("Run archive SHA-256 does not match its project reference")
        # Check the pinned file's role before extraction can replace existing data.
        if manager.read_manifest(pinned).get("reason") != "run_archive":
            raise ProjectBundleError("The referenced file is not a run archive bundle")
        manager._extract_verified_to(pinned, project_id, target)
