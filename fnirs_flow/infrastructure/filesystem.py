"""Filesystem helpers shared by scanners and archive validators."""

from __future__ import annotations

import gzip
import io
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import TextIO

MACOS_METADATA_NAMES = {".DS_Store", ".AppleDouble", ".LSOverride", "__MACOSX"}


def is_macos_metadata_path(path: str | Path | PurePosixPath) -> bool:
    """Return True for macOS Finder/AppleDouble metadata paths."""
    normalized = str(path).replace("\\", "/")
    return any(
        part.startswith("._") or part in MACOS_METADATA_NAMES
        for part in PurePosixPath(normalized).parts
    )


def is_visible_data_file(path: Path, *, root: Path | None = None) -> bool:
    """Return True for real data files, excluding macOS metadata sidecars."""
    if not path.is_file():
        return False
    comparable = path.relative_to(root) if root is not None else path
    return not is_macos_metadata_path(comparable)


def macos_metadata_ignore(_directory: str, names: list[str]) -> list[str]:
    """shutil.copytree ignore callback for Finder/AppleDouble metadata."""
    return [name for name in names if is_macos_metadata_path(name)]


def remove_macos_metadata_paths(root: str | Path) -> list[Path]:
    """Remove macOS Finder/AppleDouble metadata files created on non-native volumes."""
    return _clean_metadata(root, recursive=True)


def remove_macos_metadata_entries(root: str | Path) -> list[Path]:
    """Clean only immediate entries in a directory shared by multiple writers."""
    return _clean_metadata(root, recursive=False)


def _clean_metadata(root: str | Path, *, recursive: bool) -> list[Path]:
    base = Path(root)
    if not base.exists() or base.is_symlink():
        return []

    removed: list[Path] = []
    candidates = sorted(
        (path for path in (base.rglob("*") if recursive else base.iterdir())
         if is_macos_metadata_path(path.relative_to(base))),
        key=lambda path: len(path.parts),
        reverse=True,
    )
    for path in candidates:
        try:
            if not path.is_symlink() and path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            removed.append(path)
        except FileNotFoundError:
            continue
    return removed


def sha256_file(path: Path) -> str:
    """Hash an input file without buffering the entire recording in memory."""
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def csv_output(path: Path, *, compressed: bool) -> Iterator[TextIO]:
    """Write UTF-8 CSV, omitting volatile timestamp and path fields from gzip headers."""
    if compressed:
        with path.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as archive:
            with io.TextIOWrapper(archive, encoding="utf-8", newline="") as text:
                yield text
    else:
        with path.open("w", encoding="utf-8", newline="") as output:
            yield output
