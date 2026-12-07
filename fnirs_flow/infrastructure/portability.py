"""Portability checks for files persisted inside editable project bundles."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any, TextIO

TEXT_EXTENSIONS = {
    ".cfg",
    ".csv",
    ".html",
    ".json",
    ".jsonl",
    ".md",
    ".r",
    ".rst",
    ".svg",
    ".toml",
    ".tsv",
    ".txt",
    ".yaml",
    ".yml",
}

TRACKABLE_EXTENSIONS = TEXT_EXTENSIONS | {".pdf", ".png"}

SIGNAL_OR_WORK_EXTENSIONS = {
    ".cnt",
    ".edf",
    ".eeg",
    ".fif",
    ".h5",
    ".hdf5",
    ".joblib",
    ".mat",
    ".nc",
    ".nirx",
    ".nirs",
    ".npy",
    ".npz",
    ".pickle",
    ".pkl",
    ".set",
    ".snirf",
    ".vhdr",
    ".zarr",
}

TABULAR_EXTENSIONS = {".csv", ".tsv"}
_CSV_LIMIT_LOCK = Lock()

_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")
_EMBEDDED_LOCAL_PATH = re.compile(
    r"(?:file://|(?<![A-Za-z0-9])(?:/Users/|/home/|/Volumes/|/private/|/tmp/|/var/tmp/)"
    r"|(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\[^\\\s]+\\[^\s]+)"
)


def is_absolute_local_path(value: str) -> bool:
    """Return whether *value* is a machine-local absolute path."""
    stripped = value.strip()
    return bool(
        stripped.startswith(("/", "~/", "file://", "\\\\"))
        or _WINDOWS_ABSOLUTE.match(stripped)
    )


def contains_absolute_local_path(value: str) -> bool:
    """Check text that will be saved in a portable artifact."""
    return is_absolute_local_path(value) or _EMBEDDED_LOCAL_PATH.search(value) is not None


def _walk_path_records(value: Any, location: str = "$") -> list[str]:
    findings: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{location}.{key}"
            if isinstance(item, str):
                if contains_absolute_local_path(item):
                    findings.append(child)
            findings.extend(_walk_path_records(item, child))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            findings.extend(_walk_path_records(item, f"{location}[{index}]"))
    return findings


def portable_json_value(value: Any) -> Any:
    """Remove runtime-only paths from a value before it is persisted as JSON."""
    if isinstance(value, dict):
        return {
            key: portable_json_value(item)
            for key, item in value.items()
            if str(key) != "resolved_path"
        }
    if isinstance(value, list):
        return [portable_json_value(item) for item in value]
    if isinstance(value, tuple):
        return [portable_json_value(item) for item in value]
    if isinstance(value, str):
        if is_absolute_local_path(value):
            normalized = value.replace("\\", "/").rstrip("/")
            return normalized.rsplit("/", 1)[-1] or "<local-path>"
        return _EMBEDDED_LOCAL_PATH.sub("<local-path>", value)
    return value


def feature_freeze_identity_sha256(manifest: Mapping[str, Any]) -> str:
    """Hash the provenance fields that identify a feature freeze."""
    identity_fields = (
        "software_version",
        "git_commit",
        "config_sha256",
        "input_manifest_sha256",
        "mapping_sha256",
        "feature_table_sha256",
        "qc_table_sha256",
        "artifact_sha256",
        "command",
        "random_seed",
        "approval_status",
    )
    identity_payload = {key: manifest[key] for key in identity_fields}
    return hashlib.sha256(
        json.dumps(identity_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


@contextmanager
def portable_csv_field_limit() -> Iterator[None]:
    """Use the portable table limit while holding the process-wide CSV setting."""
    with _CSV_LIMIT_LOCK:
        original = csv.field_size_limit()
        csv.field_size_limit(max(original, 10 * 1024**2))
        try:
            yield
        finally:
            csv.field_size_limit(original)


def find_tabular_absolute_path_records(stream: TextIO, suffix: str) -> list[str]:
    """Scan logical CSV or TSV rows, including quoted multiline cells."""
    delimiter = "\t" if suffix == ".tsv" else ","
    findings = []
    try:
        with portable_csv_field_limit():
            header: list[str] = []
            for row_number, row in enumerate(csv.reader(stream, delimiter=delimiter), start=1):
                if row_number == 1:
                    header = row
                for column_number, value in enumerate(row, start=1):
                    if contains_absolute_local_path(value):
                        label = f" ({header[column_number - 1]})" if column_number <= len(header) else ""
                        findings.append(f"row {row_number}, column {column_number}{label}")
    except UnicodeDecodeError:
        return ["<not-valid-utf8>"]
    return findings


def find_absolute_path_records(path: Path, *, content: bytes | None = None) -> list[str]:
    """Return logical locations containing machine-local paths in a text artifact.

    If *content* is provided the bytes are decoded directly instead of reading from *path*.
    """
    suffix = path.suffix.lower() if path.suffix else ""
    if suffix not in TEXT_EXTENSIONS:
        return []
    if suffix in TABULAR_EXTENSIONS:
        try:
            stream = (
                path.open(encoding="utf-8", newline="") if content is None
                else io.TextIOWrapper(io.BytesIO(content), encoding="utf-8", newline="")
            )
            with stream:
                return find_tabular_absolute_path_records(stream, suffix)
        except OSError:
            return ["<not-valid-utf8>"]
    if content is not None:
        try:
            text = content.decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            return ["<not-valid-utf8>"]
    else:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ["<not-valid-utf8>"]

    if suffix == ".json":
        try:
            return _walk_path_records(json.loads(text))
        except json.JSONDecodeError:
            return ["<invalid-json>"]
    if suffix == ".jsonl":
        findings: list[str] = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                findings.extend(
                    f"line {line_number}:{item}" for item in _walk_path_records(json.loads(line))
                )
            except json.JSONDecodeError:
                findings.append(f"line {line_number}:<invalid-json>")
        return findings
    return ["text"] if _EMBEDDED_LOCAL_PATH.search(text) else []


def find_archive_absolute_path_records(zf: zipfile.ZipFile) -> list[str]:
    """Return text archive members and locations containing local paths."""
    findings: list[str] = []
    for info in zf.infolist():
        member_path = Path(info.filename)
        suffix = member_path.suffix.lower()
        if info.is_dir() or suffix not in TEXT_EXTENSIONS:
            continue
        if suffix in TABULAR_EXTENSIONS:
            with io.TextIOWrapper(zf.open(info), encoding="utf-8", newline="") as stream:
                locations = find_tabular_absolute_path_records(stream, suffix)
        else:
            locations = find_absolute_path_records(member_path, content=zf.read(info))
        findings.extend(f"{info.filename}: {location}" for location in locations)
    return findings


def format_archive_portability_error(findings: list[str]) -> str:
    """Summarize archive portability findings for CLI and API errors."""
    if not findings:
        return ""
    additional = len(findings) - 1
    suffix = f" ({additional} additional path records)" if additional else ""
    return f"Machine-local absolute path in {findings[0]}{suffix}"


def is_trackable_bundle_path(relative: PurePosixPath) -> bool:
    """Return whether a workspace file belongs in a lightweight project bundle."""
    if relative == PurePosixPath("project.json"):
        return True
    if not relative.parts:
        return False
    if relative.parts[0] == "legacy":
        return len(relative.parts) > 1
    if relative.parts[0] == "history":
        return relative.suffix.lower() in TRACKABLE_EXTENSIONS
    if relative.parts[0] != "outputs":
        return False
    if len(relative.parts) > 1 and relative.parts[1] in {"export", "work"}:
        return False
    if relative.suffix.lower() in SIGNAL_OR_WORK_EXTENSIONS:
        return False
    return relative.suffix.lower() in TRACKABLE_EXTENSIONS


def is_checksummed_atom_output(path: str) -> bool:
    """Identify portable Atom receipts and exports published with exact-byte checksums."""
    return path.startswith(("derivatives/scientific/", "derivatives/exports/"))


def normalize_project_relative_path(value: str, *, label: str = "Project data path", allow_empty: bool = False) -> str:
    """Normalize a project-data-root relative path, rejecting absolute or escaping paths."""
    raw = str(value or "").strip()
    if not raw:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must be a non-empty project-relative path")
    normalized = raw.replace("\\", "/").strip("/")
    if is_absolute_local_path(raw) or raw.startswith("~") or "://" in raw:
        raise ValueError(f"{label} must be project-relative; absolute paths are not allowed")
    if not normalized:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must be a non-empty project-relative path")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"{label} contains an unsafe path segment")
    if any(":" in part for part in parts):
        raise ValueError(f"{label} cannot contain ':'")
    return PurePosixPath(*parts).as_posix()
