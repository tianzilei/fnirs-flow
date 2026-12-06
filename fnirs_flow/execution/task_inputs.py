"""Inspect the same signal geometry and BIDS events used by MNE execution."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from fnirs_flow.data.bids_events import parse_bids_events_tsv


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
        events, ids = parse_bids_events_tsv(
            str(events_path), raw.info["sfreq"], excluded_conditions=excluded_conditions, strict=True
        )
    except (OSError, ValueError, OverflowError) as exc:
        raise TaskEventsError(str(exc)) from exc
    counts = Counter(events[:, 2].tolist())
    return {condition: counts[event_id] for condition, event_id in ids.items()}, short
