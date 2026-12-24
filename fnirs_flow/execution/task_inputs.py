"""Inspect the same signal geometry and BIDS events used by MNE execution."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fnirs_flow.data.bids_events import parse_event_rows, read_bids_rows
from fnirs_flow.data.native import NATIVE_ROLES, native_files

if TYPE_CHECKING:
    import numpy as np


class TaskSignalError(ValueError):
    pass


class TaskSignalStageError(TaskSignalError):
    pass


class TaskEventsError(ValueError):
    pass


def inspect_mne_task_inputs(
    raw_path: Path, events_path: Path, *, excluded_conditions: Any, threshold: float
) -> tuple[dict[str, int], int | None]:
    import mne_nirs  # noqa: F401
    import numpy as np

    from fnirs_flow.adapters.mne_nirs_io import MneSignalStageError, read_raw_snirf, require_cw_intensity
    from fnirs_flow.adapters.mne_nirs_preprocessing import short_channels, source_detector_distances

    try:
        raw = read_raw_snirf(raw_path, preload=False, verbose="ERROR")
        require_cw_intensity(raw)
        distances = source_detector_distances(raw.info)
        short = None
        if len(distances) and np.all(np.isfinite(distances) & (distances > 0)):
            short = int(short_channels(raw.info, threshold=threshold).sum())
    except MneSignalStageError as exc:
        raise TaskSignalStageError(str(exc)) from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise TaskSignalError(str(exc)) from exc

    try:
        events, ids = parse_task_events(
            str(events_path), raw.info["sfreq"], excluded_conditions=excluded_conditions, strict=True
        )
    except (OSError, ValueError, OverflowError) as exc:
        raise TaskEventsError(str(exc)) from exc
    counts = Counter(events[:, 2].tolist())
    return {condition: counts[event_id] for condition, event_id in ids.items()}, short


def native_events(path: Path) -> list[dict]:
    if path.suffix.lower() == ".nirs":
        from fnirs_flow.acquisition.matlab_nirs import matlab_events

        native_files(path)
        return matlab_events(path)
    from fnirs_flow.adapters.mne_nirs_io import read_raw_nirx

    raw = read_raw_nirx(path, normalized_markers=True, preload=False, verbose="ERROR")
    return [
        {"onset": float(onset), "duration": float(duration), "trial_type": str(label)}
        for onset, duration, label in zip(
            raw.annotations.onset, raw.annotations.duration, raw.annotations.description, strict=True
        ) if not str(label).lower().startswith(("bad", "edge"))
    ]


def task_event_rows(events_path: str, *, strict: bool = False) -> list[dict[str, str]]:
    path = Path(events_path)
    if path.suffix.lower() in NATIVE_ROLES:
        return [{key: str(v) for key, v in row.items()} for row in native_events(path)]
    return read_bids_rows(events_path, strict=strict)


def parse_task_events(
    events_path: str, sfreq: float, *, strict: bool = False, **options: Any,
) -> tuple[np.ndarray, dict[str, int]]:
    rows = task_event_rows(events_path, strict=strict)
    return parse_event_rows(rows, sfreq, events_path=events_path, **options)
