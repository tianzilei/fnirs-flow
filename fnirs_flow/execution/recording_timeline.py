"""Read an unchanged SNIRF channel over a requested time range."""

from __future__ import annotations

from math import ceil, isfinite
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf, signal_artifact_type
from fnirs_flow.execution.preview_timeline import PreviewPoint, sample_trace

_DIRECT_POINTS = 2000
_BUCKETS = 999


class RecordingChannel(BaseModel):
    index: int
    name: str
    kind: str
    unit: str
    bad: bool


class RecordingTimeline(BaseModel):
    recording: str
    signal_kind: str
    sampling_hz: float
    sample_count: int
    duration_s: float
    start_s: float
    end_s: float
    channels: list[RecordingChannel]
    channel: int
    downsampled: bool
    smoothing_s: float
    points: list[PreviewPoint]


def _channel_values(raw: Any, channel: int, left: int, right: int, radius: int) -> np.ndarray:
    if not radius:
        return np.asarray(raw.get_data(picks=[channel], start=left, stop=right)[0])
    start = max(0, left - radius)
    data = raw.get_data(picks=[channel], start=start, stop=min(raw.n_times, right + radius))[0]
    finite = np.isfinite(data)
    index = np.arange(len(data))
    centers = np.arange(left - start, right - start)
    # Keep gaps and limit each centered window to the continuous segment containing its sample.
    segment_start = np.maximum.accumulate(np.where(finite, 0, index + 1))
    segment_end = np.minimum.accumulate(np.where(finite, len(data), index)[::-1])[::-1]
    low = np.maximum(centers - radius, segment_start[centers])
    high = np.minimum(centers + radius + 1, segment_end[centers])
    sums = np.concatenate(([0.0], np.cumsum(np.where(finite, data, 0.0))))
    valid = finite[centers] & (high > low)
    result = np.full(centers.size, np.nan)
    np.divide(sums[high] - sums[low], high - low, out=result, where=valid)
    return result


def _stream_trace(raw: Any, channel: int, left: int, right: int, radius: int) -> list[PreviewPoint]:
    if left >= right:
        return []
    if right - left <= _DIRECT_POINTS:
        return sample_trace(_channel_values(raw, channel, left, right, radius), left)

    # Bound each HDF5 read even when the overview spans a long recording.
    chunk_size = max(128, 1_000_000 // len(raw.ch_names))
    edges = np.linspace(left, right, _BUCKETS + 1, dtype=int)
    points: list[PreviewPoint] = []
    bucket = 0
    complete = True
    preceding_complete = False
    extrema: tuple[tuple[int, float], tuple[int, float]] | None = None
    endpoint: tuple[int, float] | None = None
    for chunk_start in range(left, right, chunk_size):
        chunk_stop = min(right, chunk_start + chunk_size)
        data = _channel_values(raw, channel, chunk_start, chunk_stop, radius)
        cursor = chunk_start
        while cursor < chunk_stop:
            end = min(chunk_stop, int(edges[bucket + 1]))
            values = data[cursor - chunk_start:end - chunk_start]
            finite = np.flatnonzero(np.isfinite(values))
            complete &= finite.size == values.size
            if finite.size:
                valid = values[finite]
                if bucket == 0 and endpoint is None:
                    endpoint = (cursor + int(finite[0]), float(valid[0]))
                elif bucket == _BUCKETS - 1:
                    endpoint = (cursor + int(finite[-1]), float(valid[-1]))
                minimum, maximum = int(valid.argmin()), int(valid.argmax())
                low = (cursor + int(finite[minimum]), float(valid[minimum]))
                high = (cursor + int(finite[maximum]), float(valid[maximum]))
                if extrema is not None:
                    low = min((low, extrema[0]), key=lambda item: item[1])
                    high = max((high, extrema[1]), key=lambda item: item[1])
                extrema = (low, high)
            if end == edges[bucket + 1]:
                selected = set(extrema or ())
                if endpoint is not None:
                    selected.add(endpoint)
                for index, (sample, value) in enumerate(sorted(selected)):
                    points.append(PreviewPoint(
                        sample=sample, value=value, connected=complete and (index > 0 or preceding_complete),
                    ))
                preceding_complete = complete and extrema is not None
                bucket += 1
                complete = True
                extrema = None
                endpoint = None
            cursor = end
    return points


def read_recording_timeline(
    path: Path, recording: str, channel: int, start_s: float, end_s: float | None, smoothing_s: float = 0,
) -> RecordingTimeline:
    from mne._fiff.constants import FIFF

    raw = read_raw_snirf(path, preload=False, verbose="ERROR")
    names = raw.ch_names
    if not 0 <= channel < len(names):
        raise ValueError("Select a channel from this recording.")
    sfreq = float(raw.info["sfreq"])
    if not isfinite(sfreq) or sfreq <= 0 or raw.n_times < 1:
        raise ValueError("The recording has no usable sampling axis.")
    duration = raw.n_times / sfreq
    end = duration if end_s is None else min(duration, end_s)
    if not 0 <= start_s < end:
        raise ValueError("Select a time range inside the recording.")
    left = ceil(start_s * sfreq)
    right = min(raw.n_times, ceil(end * sfreq))
    radius = max(1, int(smoothing_s * sfreq / 2)) if smoothing_s else 0
    if radius > 8192:
        raise ValueError("Choose a shorter smoothing window for this sampling rate.")
    units = {FIFF.FIFF_UNIT_V: "V", FIFF.FIFF_UNIT_MOL: "M", FIFF.FIFF_UNIT_RAD: "rad"}
    bads = set(raw.info["bads"])
    return RecordingTimeline(
        recording=recording, signal_kind=signal_artifact_type(raw), sampling_hz=sfreq, sample_count=raw.n_times,
        duration_s=duration, start_s=start_s, end_s=end,
        channels=[
            RecordingChannel(index=index, name=name, kind=kind,
                             unit="OD" if kind == "fnirs_od" else units.get(raw.info["chs"][index]["unit"], ""),
                             bad=name in bads)
            for index, (name, kind) in enumerate(zip(names, raw.get_channel_types(), strict=True))
        ],
        channel=channel, downsampled=right - left > _DIRECT_POINTS, smoothing_s=smoothing_s,
        points=_stream_trace(raw, channel, left, right, radius),
    )


def validate_annotation_location(path: Path, channel: int, time_s: float) -> None:
    raw = read_raw_snirf(path, preload=False, verbose="ERROR")
    if not 0 <= channel < len(raw.ch_names) or not 0 <= time_s < raw.n_times / float(raw.info["sfreq"]):
        raise ValueError("Select a channel and a time inside the recording.")
