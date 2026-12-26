"""Discovery, identity gating and channel annotation contracts for processed-Hb."""

from __future__ import annotations

import csv
import hashlib
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fnirs_flow.data.tabular import read_delimited_rows
from fnirs_flow.infrastructure.filesystem import sha256_file


@dataclass(frozen=True)
class ChannelAnnotationTable:
    rows: tuple[dict[str, Any], ...]
    mapping_version: str = ""
    mapping_sha256: str = ""

    def __iter__(self):
        return iter(self.rows)

    def __len__(self):
        return len(self.rows)


def _identity(path: Path) -> tuple[str, str]:
    text = path.stem
    subject = re.search(r"(?:sub(?:ject)?[-_])([A-Za-z0-9]+)", text, re.I)
    session = re.search(r"(?:ses(?:sion)?[-_])([A-Za-z0-9]+)", text, re.I)
    return (subject.group(1) if subject else text.split("_")[0], session.group(1) if session else "01")


def build_processed_hb_manifest(
    root: str | Path,
    *,
    companion_pattern: str = "{stem}.csv",
    mapping: Mapping[str, str] | None = None,
    expected_channel_count: int | None = None,
    allowed_probe_roles: Iterable[str] = ("subject_re",),
    config_version: str = "1",
    fail_on_error: bool = True,
    output_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Recursively discover ``*_RE.TXT`` and pair companion CSV files.

    Ambiguous/missing pairs and disallowed probe roles are emitted as excluded
    records, preserving an auditable fail-closed decision.
    """
    base = Path(root).expanduser().resolve()
    out = []
    seen_ids = set()
    allowed = set(allowed_probe_roles)
    signals = sorted(set(base.rglob("*_RE.TXT")) | set(base.rglob("*_OP.TXT")))
    for signal in signals:
        rel = signal.relative_to(base).as_posix()
        subject, session = _identity(signal)
        sid = mapping.get(rel, mapping.get(signal.name, "")) if mapping else ""
        subject_id = sid or subject
        session_id = session
        fnirs_id = f"{subject_id}::{session_id}"
        pair_id = fnirs_id
        role = (
            "subject_re"
            if signal.name.upper().endswith("_RE.TXT")
            else ("operator_op" if signal.name.upper().endswith("_OP.TXT") else "unknown")
        )
        names = [companion_pattern.format(stem=signal.stem, name=signal.name)]
        if signal.stem.upper().endswith("_RE"):
            names.append(companion_pattern.format(stem=signal.stem[:-3], name=signal.name))
        matches: list[Path] = []
        for name in names:
            matches.extend(signal.parent.glob(name))
        matches = list({p.resolve(): p for p in matches}.values())
        reason = ""
        status = "available"
        companion_path = ""
        if fnirs_id in seen_ids:
            status, reason = "excluded", "IDENTITY_CONFLICT"
        elif role not in allowed:
            status, reason = "excluded", "PROBE_ROLE_NOT_ALLOWED"
        elif len(matches) != 1:
            status, reason = "excluded", "COMPANION_MISSING" if not matches else "COMPANION_AMBIGUOUS"
        else:
            companion_path = matches[0].relative_to(base).as_posix()
        if role in allowed:
            seen_ids.add(fnirs_id)
        companion_obj = matches[0] if companion_path else None
        out.append(
            {
                "subject_id": subject_id,
                "session_id": session_id,
                "fnirs_record_id": fnirs_id,
                "record_pair_id": pair_id,
                "probe_role": role,
                "signal_path": rel,
                "companion_csv_path": companion_path,
                "signal_size_bytes": signal.stat().st_size,
                "signal_sha256": sha256_file(signal),
                "companion_size_bytes": companion_obj.stat().st_size if companion_obj else "",
                "companion_sha256": sha256_file(companion_obj) if companion_obj else "",
                "status": status,
                "reason_code": reason,
                "expected_channel_count": expected_channel_count,
                "config_version": config_version,
            }
        )
    if fail_on_error:
        errors = [r for r in out if r["status"] != "available"]
        if errors:
            raise ValueError(f"processed-Hb manifest discovery failed: {len(errors)} record(s) excluded")
    if output_path:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        fields = (
            list(out[0])
            if out
            else [
                "subject_id",
                "session_id",
                "fnirs_record_id",
                "record_pair_id",
                "probe_role",
                "signal_path",
                "companion_csv_path",
                "signal_size_bytes",
                "signal_sha256",
                "status",
                "reason_code",
            ]
        )
        with target.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            w.writerows(out)
    return out


def join_channel_annotation_table(
    channel_data: str | Path | Iterable[Mapping[str, Any]],
    channels: Iterable[Any],
    *,
    expected_channel_count: int | None = None,
    allowed_probe_roles: Iterable[str] = ("subject_re",),
    mapping_version: str = "",
) -> ChannelAnnotationTable:
    """Load and uniquely join channel annotations; fail closed on missing/duplicates."""
    required_fields = {
        "channel_id",
        "vendor_channel_number",
        "source_id",
        "detector_id",
        "source_detector_pair",
        "aal_label",
        "roi_label",
        "laterality",
        "localization_method",
        "mapping_source",
        "probe_role",
    }
    if isinstance(channel_data, (str, Path)):
        path = Path(channel_data)
        rows = read_delimited_rows(path, require_header=False)
        digest = sha256_file(path)
    else:
        rows = [dict(r) for r in channel_data]
        digest = hashlib.sha256(repr(rows).encode()).hexdigest()
    from .identity import parse_channel_number

    vendor_index: dict[int, dict[str, Any]] = {}
    vendor_numbers: set[int] = set()
    source_detector_pairs: set[str] = set()
    for source_row in rows:
        missing = [f for f in required_fields if not str(source_row.get(f) or "").strip()]
        if missing:
            raise ValueError(f"channel annotation missing required fields: {missing}")
        axes = ("mni_x", "mni_y", "mni_z")
        if not any(str(source_row.get(k, "")).strip() for k in axes):
            axes = ("x", "y", "z")
        try:
            coords = [float(source_row[k]) for k in axes]
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("channel annotation missing or invalid coordinates") from exc
        if not all(map(math.isfinite, coords)):
            raise ValueError("channel annotation coordinates must be finite")
        vendor_number = parse_channel_number(source_row["vendor_channel_number"])
        channel_number = parse_channel_number(source_row["channel_id"])
        if vendor_number is None or channel_number != vendor_number:
            raise ValueError("channel annotation identity is unknown or ambiguous")
        if vendor_number in vendor_numbers:
            raise ValueError(f"duplicate vendor channel number: {vendor_number!r}")
        pair = str(source_row["source_detector_pair"]).strip()
        if pair in source_detector_pairs:
            raise ValueError(f"duplicate source-detector pair: {pair!r}")
        vendor_index[vendor_number] = source_row
        vendor_numbers.add(vendor_number)
        source_detector_pairs.add(pair)
    channels = list(channels)
    names = [str(getattr(c, "channel", c)) for c in channels]
    numbers = [parsed for name in names if (parsed := parse_channel_number(name)) is not None]
    if len(set(numbers)) != len(names):
        raise ValueError("channel identities are unknown or not one-to-one")
    for channel, number in zip(channels, numbers):
        declared = getattr(channel, "vendor_channel_number", number)
        if parse_channel_number(declared) != number:
            raise ValueError("channel identity is ambiguous")
    if expected_channel_count is not None and len(names) != expected_channel_count:
        raise ValueError(f"expected {expected_channel_count} channels, observed {len(names)}")
    if expected_channel_count is not None and len(rows) != expected_channel_count:
        raise ValueError(f"expected {expected_channel_count} channel annotations, observed {len(rows)}")
    joined: list[dict[str, Any]] = []
    allowed = set(allowed_probe_roles)
    if set(vendor_index) - set(numbers):
        raise ValueError("channel annotation contains unknown channels")
    for number, name in zip(numbers, names):
        row: dict[str, Any] | None = vendor_index.get(number)
        if row is None:
            raise ValueError(f"missing channel annotation for {name}")
        role = row.get("probe_role", "subject_re")
        if role not in allowed:
            raise ValueError(f"probe role not allowed for channel {name}: {role}")
        item: dict[str, Any] = dict(row)
        item["channel_id"] = name
        item["vendor_channel_number"] = number
        item["mapping_sha256"] = digest
        item["mapping_version"] = str(item.get("mapping_version") or mapping_version).strip()
        if not item["mapping_version"]:
            raise ValueError(f"mapping version is required for channel {name}")
        joined.append(item)
    return ChannelAnnotationTable(tuple(joined), mapping_version, digest)
