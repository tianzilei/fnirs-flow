"""Read an unchanged SNIRF channel over a requested time range."""

from __future__ import annotations

from math import ceil, fsum, isfinite, ulp
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import BaseModel

from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf, signal_artifact_type
from fnirs_flow.analysis.numerics import finite_mean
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
    valid = finite[centers] & (high > low)
    result = np.full(centers.size, np.nan)
    # Prefix differences are fast but can lose a low-amplitude segment after
    # a large baseline, even if the two segments are separated by NaNs.
    with np.errstate(over="ignore", invalid="ignore"):
        sums = np.concatenate(([0.0], np.cumsum(np.where(finite, data, 0.0), dtype=float)))
        local = sums[high] - sums[low]
        np.divide(local, high - low, out=result, where=valid)
        # Cancellation can occur inside a window even if both prefixes
        # are zero. Include the largest magnitude accumulated so far.
        peaks = np.maximum.accumulate(np.where(finite, np.abs(data), 0.0))
        scale = np.maximum(np.abs(sums[low]), peaks[np.maximum(high - 1, 0)])
        unstable = ~np.isfinite(local) | (np.abs(local) < scale * 1e-5)
    for i in np.flatnonzero(valid & unstable):
        window = data[low[i]:high[i]]
        try:
            result[i] = fsum(window) / len(window)
        except OverflowError:
            # Scaling all samples down can erase a tiny surviving term.
            result[i] = finite_mean(window)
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


def _first_sample(seconds: float, frequency: float) -> int:
    """Ceiling with a two-ULP allowance for exact decimal grid boundaries."""
    position = seconds * frequency
    nearest = round(position)
    return nearest if abs(position - nearest) <= 2 * ulp(position) else ceil(position)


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
    if not isfinite(duration) or (end_s is not None and not isfinite(end_s)):
        raise ValueError("Select a finite time range.")
    if not isfinite(smoothing_s) or smoothing_s < 0 or not isfinite(smoothing_s * sfreq):
        raise ValueError("Choose a finite nonnegative smoothing window.")
    end = duration if end_s is None else min(duration, end_s)
    if not 0 <= start_s < end:
        raise ValueError("Select a time range inside the recording.")
    left = _first_sample(start_s, sfreq)
    right = min(raw.n_times, _first_sample(end, sfreq))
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
    sfreq = float(raw.info["sfreq"])
    if (not isfinite(sfreq) or sfreq <= 0 or not 0 <= channel < len(raw.ch_names)
            or not 0 <= time_s < raw.n_times / sfreq):
        raise ValueError("Select a channel and a time inside the recording.")
