"""Masked smoothing-spline subtraction and segment alignment for OD recordings."""

from __future__ import annotations

from typing import Any

import numpy as np


def mara_correct(data: np.ndarray, artifact_mask: Any, sfreq: float, *, smoothing: float = 0.99) -> np.ndarray:
    if data.ndim != 2 or not data.size or not np.isfinite(data).all():
        raise ValueError("MARA requires a finite channel-by-time OD array.")
    if not np.isfinite(sfreq) or sfreq <= 0:
        raise ValueError("MARA requires a positive finite sampling rate.")
    if not np.isfinite(smoothing) or not 0 <= smoothing <= 1:
        raise ValueError("MARA smoothing must be between zero and one.")
    mask = np.asarray(artifact_mask)
    if mask.shape == (data.shape[1],):
        mask = np.broadcast_to(mask, data.shape)
    if mask.dtype.kind != "b" or mask.shape != data.shape or mask.all(axis=1).any():
        raise ValueError("MARA needs an explicit Boolean artifact mask with clean anchors on each channel.")
    try:
        from csaps import csaps  # type: ignore[import-not-found, import-untyped]
    except ImportError:
        raise ImportError("MARA requires fnirs-flow[motion-splines].") from None

    def window(length: int) -> int:
        if length < 0.3 * sfreq:
            return length
        return max(1, int(0.3 * sfreq if length < 3 * sfreq else length / 10))

    corrected = data.copy().astype(float)
    if not np.isfinite((data.shape[1] - 1) / float(sfreq)):
        raise ValueError("MARA time range exceeds floating-point limits.")
    times = np.arange(data.shape[1]) / sfreq
    for channel, flagged in enumerate(mask):
        if not flagged.any():
            continue
        bounds = np.concatenate(([0], np.flatnonzero(np.diff(flagged)) + 1, [len(flagged)]))
        segments = [slice(a, b) for a, b in zip(bounds[:-1], bounds[1:], strict=True)]
        for segment in segments:
            if flagged[segment.start]:
                if segment.stop - segment.start < 2:
                    raise ValueError("A MARA artifact interval needs at least two samples for a spline.")
                corrected[channel, segment] -= csaps(
                    times[segment], data[channel, segment], times[segment], smooth=smoothing
                )
        anchor = next(index for index, segment in enumerate(segments) if not flagged[segment.start])
        for index in range(anchor + 1, len(segments)):
            previous = corrected[channel, segments[index - 1]]
            current = corrected[channel, segments[index]]
            current += previous[-window(len(previous)) :].mean() - current[: window(len(current))].mean()
        for index in range(anchor - 1, -1, -1):
            following = corrected[channel, segments[index + 1]]
            current = corrected[channel, segments[index]]
            current += following[: window(len(following))].mean() - current[-window(len(current)) :].mean()
    return corrected
