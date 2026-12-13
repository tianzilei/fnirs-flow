"""Compact filenames for scientific outputs and their legacy receipt paths."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

SCIENTIFIC_RECEIPTS = frozenset({
    "artifact_manifest.json", "execution_summary.json", "action_attempt.json",
    "provenance_log.json", "failure_manifest.json",
})
_ROOT = "derivatives/scientific/"
_LEGACY_RESULT = re.compile(r"[0-9a-f]{16}-([0-9a-f]{64})_result\.json")
_LEGACY_DOCUMENT = re.compile(r"([0-9a-f]{64})-(.+)")


def scientific_filenames(digest: str, document: str | None = None) -> Iterator[str]:
    """Use more of the content digest only if a different file owns the short name."""
    suffix = "_result.json" if document is None else f"-{document}"
    for length in (16, 20, 24, 32):
        yield digest[:length] + suffix


def compact_scientific_paths(names: Iterable[str]) -> dict[str, str]:
    """Allocate stable, case-insensitively distinct member names before writing receipts."""
    paths = sorted(name for name in names if name.casefold().startswith(_ROOT))
    occupied = {name.rstrip("/").casefold() for name in paths}
    aliases: dict[str, str] = {}
    for path in paths:
        if not path.startswith(_ROOT):
            continue
        parts = path.removeprefix(_ROOT).split("/")
        if len(parts) == 2:
            match = _LEGACY_RESULT.fullmatch(parts[-1])
        elif len(parts) == 3 and parts[1] == "documents":
            match = _LEGACY_DOCUMENT.fullmatch(parts[-1])
        else:
            continue
        if not match:
            continue
        parent = path.rsplit("/", 1)[0]
        for name in scientific_filenames(*match.groups()):
            member = f"{parent}/{name}"
            if member.casefold() not in occupied:
                occupied.add(member.casefold())
                aliases[path] = member
                break
        else:
            raise ValueError(f"Scientific output filename collision in {parent}")
    return aliases


def remap_scientific_references(value: Any, aliases: Mapping[str, str]) -> Any:
    """Update exact artifact paths in portable receipts, including attempt-scoped URIs."""
    if not aliases:
        return value
    if isinstance(value, dict):
        return {key: remap_scientific_references(item, aliases) for key, item in value.items()}
    if isinstance(value, list):
        return [remap_scientific_references(item, aliases) for item in value]
    if isinstance(value, str):
        prefix, root, tail = value.replace("\\", "/").rpartition(_ROOT)
        if root and (not prefix or prefix.endswith("/")) and root + tail in aliases:
            return prefix + aliases[root + tail]
    return value
