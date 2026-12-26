"""Event ingestion shared by task preflight and execution."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from math import floor, isclose, isfinite
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.data.tabular import inclusion_flag, numeric_cell


@dataclass(frozen=True)
class BidsEventAudit:
    source_row: int
    condition: str
    onset_s: float | None
    duration_s: float | None
    onset_sample: int | None
    duration_samples: int | None
    exclusion: str = ""


def onset_sample_index(onset: float, sfreq: float) -> int:
    """Find the containing bin, accounting for roundoff at grid boundaries."""
    position = onset * sfreq
    if not isfinite(position) or not isfinite(sfreq) or sfreq <= 0:
        raise ValueError("Expected finite onset and positive sampling frequency")
    nearest = round(position)
    sample = nearest if isclose(position, nearest, abs_tol=1e-8, rel_tol=0) else floor(position)
    return min(sample, -1) if onset < 0 else sample


def _optional_time(value: Any) -> float | None:
    try:
        seconds = numeric_cell(value)
    except (TypeError, ValueError):
        return None
    return seconds if isfinite(seconds) else None


def read_bids_rows(events_path: str, *, strict: bool = False) -> list[dict[str, str]]:
    path = Path(events_path)
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, delimiter="\t")
        if strict and not {"onset", "duration", "trial_type"}.issubset(reader.fieldnames or []):
            raise ValueError("Expected onset, duration, and trial_type columns.")
        fields = reader.fieldnames or []
        if len(set(fields)) != len(fields):
            raise ValueError("BIDS event table has duplicate columns")
        rows = list(reader)
        if any(None in row or None in row.values() for row in rows):
            raise ValueError("BIDS event rows must match the declared columns")
        return rows


def parse_bids_events_tsv(
    events_path: str,
    sfreq: float,
    *,
    expected_conditions: Any = None,
    excluded_conditions: Any = None,
    strict: bool = False,
    audit: list[BidsEventAudit] | None = None,
) -> tuple[np.ndarray, dict[str, int]]:
    """Parse a BIDS events TSV into MNE events array and event_id dict.

    Returns:
        (events, event_id) where events is (n_events, 3) array
        with columns [sample, duration_samples, event_id_int], and event_id maps
        condition names to integer IDs.
    """
    rows = read_bids_rows(events_path, strict=strict)
    return parse_event_rows(rows, sfreq, events_path=events_path, expected_conditions=expected_conditions,
                            excluded_conditions=excluded_conditions, audit=audit)


def parse_event_rows(
    rows: list[dict[str, str]], sfreq: float, *, events_path: str,
    expected_conditions: Any = None, excluded_conditions: Any = None,
    audit: list[BidsEventAudit] | None = None,
) -> tuple[np.ndarray, dict[str, int]]:
    if not isfinite(sfreq) or sfreq <= 0:
        raise ValueError("Event sampling frequency must be finite and positive")
    if not rows:
        raise ValueError(f"Empty events file: {events_path}")

    # Determine onset column
    onset_key = None
    for key in ("onset", "Onset", "ONSET"):
        if key in rows[0]:
            onset_key = key
            break
    if onset_key is None:
        raise ValueError(f"No 'onset' column found in {events_path}. Columns: {list(rows[0].keys())}")

    # Determine trial_type / condition column
    cond_key = None
    for key in ("trial_type", "condition", "stim_type", "value"):
        if key in rows[0]:
            cond_key = key
            break

    # Honor dataset-level exclusion decisions. BIDS permits extra columns;
    # some datasets use ``include`` as the final trial eligibility flag.
    has_include = "include" in rows[0]

    def included(row: dict[str, str]) -> bool:
        return not has_include or inclusion_flag(row.get("include", "1"))

    selected = [row for row in rows if included(row)]
    if not selected:
        raise ValueError(f"No included events in {events_path}")

    excluded = {
        str(value).strip()
        for value in (excluded_conditions or [])
        if str(value).strip()
    }

    # Build the observed condition set after explicit trial exclusions.
    conditions_seen: list[str] = []
    for row in selected:
        cond = str(row.get(cond_key, "unknown") if cond_key else "unknown").strip()
        if not cond or cond.lower() == "nan" or cond in excluded:
            continue
        if cond not in conditions_seen:
            conditions_seen.append(cond)
    if not conditions_seen:
        raise ValueError(f"No task events after filtering {events_path}")
    declared = [str(value).strip() for value in (expected_conditions or []) if str(value).strip()]
    if len(declared) != len(set(declared)):
        raise ValueError("EVENT_CONDITION_MISMATCH: duplicate declared conditions")
    if declared:
        missing = [condition for condition in declared if condition not in conditions_seen]
        unexpected = [condition for condition in conditions_seen if condition not in declared]
        if missing or unexpected:
            raise ValueError(
                "EVENT_CONDITION_MISMATCH: declared and observed event conditions differ; "
                f"missing={missing}, unexpected={unexpected}, excluded={sorted(excluded)}"
            )
        ordered_conditions = declared
    else:
        ordered_conditions = conditions_seen
    event_id = {name: i + 1 for i, name in enumerate(ordered_conditions)}

    # Build events array [sample, duration_samples, event_id_int].
    events = []
    for row_number, row in enumerate(rows, start=2):
        cond = str(row.get(cond_key, "unknown") if cond_key else "unknown").strip()
        if not included(row):
            if audit is not None:
                audit.append(BidsEventAudit(
                    row_number, cond, _optional_time(row.get(onset_key)),
                    _optional_time(row.get("duration")), None, None, "include_flag",
                ))
            continue
        onset = numeric_cell(row[onset_key])
        declared_duration = row.get("duration")
        duration = numeric_cell(0 if declared_duration in (None, "") else declared_duration)
        position = onset * sfreq
        if not isfinite(position) or not isfinite(duration * sfreq):
            raise ValueError(f"Non-finite timing on events row {row_number}")
        if duration < 0:
            raise ValueError(f"Negative duration on events row {row_number}")
        sample = onset_sample_index(onset, sfreq)
        duration_samples = 0 if duration == 0 else max(1, round(duration * sfreq))
        if onset < 0 and duration > 0:
            # Retain the signed onset for the audit. The design and the
            # preview clip at zero, so round only the observed duration.
            end = onset + duration
            if end > 0:
                duration_samples = -sample + max(1, round(end * sfreq))
            else:
                duration_samples = min(duration_samples, -sample)
        # Downstream slicing also needs the exclusive stop to fit a signed index.
        bounds = np.iinfo(np.intp)
        if sample < bounds.min or max(duration_samples, sample + duration_samples) > bounds.max:
            raise ValueError(f"Sample range exceeds integer bounds on events row {row_number}")
        eid = 0 if cond in excluded else event_id.get(cond, 0)
        if eid:
            events.append([sample, duration_samples, eid])
        if audit is not None:
            reason = "" if eid else "excluded_condition" if cond in excluded else "missing_condition"
            audit.append(BidsEventAudit(
                row_number, cond, onset, duration if declared_duration else None, sample, duration_samples, reason,
            ))

    return np.array(events, dtype=int), event_id
