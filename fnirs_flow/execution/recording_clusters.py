"""Automatic or fixed-count clusters of signal shapes in a recording window."""

from __future__ import annotations

from math import ceil, isfinite
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel

from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf

_MIN_PAIRED_SAMPLES = 20
_MAX_SAMPLED_TIMES = 4096
_THRESHOLD = 0.8
_NO_OVERLAP_DISTANCE = 3.0
_MAX_MEDOID_UPDATES = 30


class RecordingSignalCluster(BaseModel):
    signal: str
    channels: list[int]


class RecordingChannelClusters(BaseModel):
    recording: str
    start_s: float
    end_s: float
    method: Literal["auto", "k_medoids"]
    threshold: float | None
    k: int | None
    sampled_times: int
    clusters: list[RecordingSignalCluster]
    unclustered: list[int]
    insufficient: list[int]


def _detrend(data: np.ndarray, positions: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fit the slope using only observed points and leave missing samples out."""
    finite = np.isfinite(data)
    observed = np.where(finite, data, 0.0)
    amplitude = np.max(np.abs(observed), axis=1, keepdims=True)
    normalized = observed / np.where(amplitude > 0, amplitude, 1.0)
    count = finite.sum(axis=1, keepdims=True)
    denominator = np.maximum(count, 1)
    time = (positions - positions[0]) / (positions[-1] - positions[0])
    centered_time = np.where(finite, time - (finite @ time)[:, None] / denominator, 0.0)
    centered = np.where(finite, normalized - normalized.sum(axis=1, keepdims=True) / denominator, 0.0)
    spread = np.sum(centered_time**2, axis=1, keepdims=True)
    slope = np.divide(np.sum(centered * centered_time, axis=1, keepdims=True), spread,
                      out=np.zeros_like(spread), where=spread > 0)
    residual = centered - slope * centered_time
    tolerance = 32 * np.finfo(float).eps * np.sqrt(count[:, 0])
    usable = (count[:, 0] >= _MIN_PAIRED_SAMPLES) & (np.linalg.norm(residual, axis=1) > tolerance)
    return residual, finite, usable


def _correlation_distances(
    data: np.ndarray, finite: np.ndarray, channels: np.ndarray, missing_distance: float,
) -> np.ndarray:
    centered = data[channels]
    mask = finite[channels].astype(float)
    overlap = mask @ mask.T
    denominator = np.maximum(overlap, 1)
    totals = centered @ mask.T
    variances = np.maximum(0, centered**2 @ mask.T - totals**2 / denominator)
    covariance = centered @ centered.T - totals * totals.T / denominator
    scale = np.sqrt(variances * variances.T)
    supported = (scale > 0) & (overlap >= _MIN_PAIRED_SAMPLES)
    correlation = np.divide(covariance, scale, out=np.zeros_like(covariance), where=supported)
    distances = np.where(supported, np.clip(1 - correlation, 0, 2), missing_distance)
    np.fill_diagonal(distances, 0.0)
    return distances


def _complete_link(data: np.ndarray, finite: np.ndarray, channels: np.ndarray) -> list[list[int]]:
    from scipy.cluster.hierarchy import fcluster, linkage

    if channels.size < 2:
        return []
    distances = _correlation_distances(data, finite, channels, missing_distance=2.0)
    distances = distances[np.triu_indices(channels.size, k=1)]
    assignments = fcluster(linkage(distances, method="complete"), t=1 - _THRESHOLD + 1e-12, criterion="distance")
    groups: dict[int, list[int]] = {}
    for channel, group in zip(channels.tolist(), assignments.tolist(), strict=True):
        groups.setdefault(group, []).append(channel)
    return [group for group in groups.values() if len(group) > 1]


def _allocate_clusters(groups: dict[str, list[int]], k: int) -> dict[str, int]:
    """Give each signal group a cluster, then distribute the rest by channels per cluster."""
    smallest, largest = len(groups), sum(map(len, groups.values()))
    if not largest:
        raise ValueError("No channels have enough variable samples for fixed k in this time window.")
    if not smallest <= k <= largest:
        raise ValueError(f"Use k between {smallest} and {largest} for this time window.")
    counts = dict.fromkeys(groups, 1)
    for _ in range(k - smallest):
        signal = max((name for name in groups if counts[name] < len(groups[name])),
                     key=lambda name: len(groups[name]) / counts[name])
        counts[signal] += 1
    return counts


def _nearest_medoids(distances: np.ndarray, medoids: list[int]) -> np.ndarray:
    labels: np.ndarray = distances[:, medoids].argmin(axis=1)
    # Each representative belongs to its own cluster, including identical-channel ties.
    labels[medoids] = np.arange(len(medoids))
    return labels


def _fixed_k(data: np.ndarray, finite: np.ndarray, channels: np.ndarray, k: int) -> list[list[int]]:
    distances = _correlation_distances(data, finite, channels, missing_distance=_NO_OVERLAP_DISTANCE)
    medoids = [int(distances.sum(axis=1).argmin())]
    nearest = distances[:, medoids[0]].copy()
    while len(medoids) < k:
        nearest[medoids] = -1
        next_medoid = int(nearest.argmax())
        medoids.append(next_medoid)
        nearest = np.minimum(nearest, distances[:, next_medoid])

    for _ in range(_MAX_MEDOID_UPDATES):
        assigned = _nearest_medoids(distances, medoids)
        updated = []
        for label, medoid in enumerate(medoids):
            members = np.flatnonzero(assigned == label)
            costs = distances[np.ix_(members, members)].sum(axis=1)
            best = int(costs.argmin())
            current = int(np.searchsorted(members, medoid))
            updated.append(int(members[best]) if costs[best] < costs[current] else medoid)
        if updated == medoids:
            break
        medoids = updated
    else:
        raise ValueError("Channel medoids did not converge within the iteration limit.")

    return [
        channels[(assigned == label) & (distances[:, medoid] < _NO_OVERLAP_DISTANCE)].tolist()
        for label, medoid in enumerate(medoids)
    ]


def _cluster_samples(data: np.ndarray, positions: np.ndarray, signals: list[str], k: int | None = None) -> tuple[
    list[RecordingSignalCluster], list[int], list[int],
]:
    residual, finite, usable = _detrend(data, positions)
    groups: dict[str, list[int]] = {}
    for index in np.flatnonzero(usable).tolist():
        groups.setdefault(signals[index], []).append(index)
    allocation = _allocate_clusters(groups, k) if k is not None else None
    clusters: list[RecordingSignalCluster] = []
    for signal, indices in groups.items():
        channel_ids = np.asarray(indices)
        member_groups = (_complete_link(residual, finite, channel_ids) if allocation is None
                         else _fixed_k(residual, finite, channel_ids, allocation[signal]))
        clusters.extend(RecordingSignalCluster(signal=signal, channels=group) for group in member_groups)
    clusters.sort(key=lambda cluster: (-len(cluster.channels), cluster.channels[0]))
    assigned = {index for cluster in clusters for index in cluster.channels}
    unclustered = [index for index in np.flatnonzero(usable).tolist() if index not in assigned]
    return clusters, unclustered, np.flatnonzero(~usable).tolist()


def _signal_label(raw: Any, index: int, kind: str) -> str:
    if kind in {"hbo", "hbr"}:
        return {"hbo": "HbO", "hbr": "HbR"}[kind]
    if kind.startswith("fnirs_"):
        wavelength = raw.info["chs"][index]["loc"][9]
        unit = {"fnirs_cw_amplitude": "Intensity", "fnirs_od": "Optical density"}.get(kind, kind.removeprefix("fnirs_"))
        if isfinite(wavelength) and wavelength > 0:
            return f"{unit} {wavelength:g} nm"
        return unit
    return kind


def _aligned_samples(raw: Any, positions: np.ndarray) -> np.ndarray:
    data = np.empty((len(raw.ch_names), positions.size))
    chunk_size = max(128, 1_000_000 // len(raw.ch_names))
    offset = 0
    while offset < positions.size:
        start = int(positions[offset])
        stop_index = int(np.searchsorted(positions, start + chunk_size))
        stop = int(positions[stop_index - 1]) + 1
        values = raw.get_data(start=start, stop=stop)
        data[:, offset:stop_index] = values[:, positions[offset:stop_index] - start]
        offset = stop_index
    return data


def cluster_recording_channels(
    path: Path, recording: str, start_s: float, end_s: float | None, k: int | None = None,
) -> RecordingChannelClusters:
    raw = read_raw_snirf(path, preload=False, verbose="ERROR")
    sfreq = float(raw.info["sfreq"])
    if not isfinite(sfreq) or sfreq <= 0 or raw.n_times < 1:
        raise ValueError("The recording has no usable sampling axis.")
    duration = raw.n_times / sfreq
    end = duration if end_s is None else min(duration, end_s)
    if not 0 <= start_s < end:
        raise ValueError("Select a time range inside the recording.")
    start_sample = ceil(start_s * sfreq)
    stop_sample = min(raw.n_times, ceil(end * sfreq))
    count = min(max(stop_sample - start_sample, 0), _MAX_SAMPLED_TIMES)
    if count < _MIN_PAIRED_SAMPLES:
        if k is not None:
            raise ValueError("Choose a time window with at least 20 samples for fixed k.")
        clusters: list[RecordingSignalCluster] = []
        unclustered: list[int] = []
        insufficient = list(range(len(raw.ch_names)))
    else:
        positions = np.linspace(start_sample, stop_sample - 1, count, dtype=int)
        signals = [_signal_label(raw, index, kind) for index, kind in enumerate(raw.get_channel_types())]
        clusters, unclustered, insufficient = _cluster_samples(_aligned_samples(raw, positions), positions, signals, k)
    return RecordingChannelClusters(
        recording=recording, start_s=start_s, end_s=end, method="auto" if k is None else "k_medoids",
        threshold=_THRESHOLD if k is None else None, k=k, sampled_times=count,
        clusters=clusters, unclustered=unclustered, insufficient=insufficient,
    )
