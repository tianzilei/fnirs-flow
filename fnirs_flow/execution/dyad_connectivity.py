"""Zero-lag Pearson hyperscanning with within-dyad time-shift inference."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import product
from math import prod
from typing import Any

import numpy as np

from fnirs_flow.execution.scientific_connectivity import scaled_signals, varying_signals
from fnirs_flow.execution.scientific_inference import positive_count, random_seed


def dyad_connectivity(
    records: Any,
    *,
    surrogate: str,
    n_permutations: int = 999,
    random_state: int = 0,
    exact: bool = False,
    min_shift_samples: int = 1,
) -> dict[str, Any]:
    if surrogate != "circular_shift":
        raise ValueError("Select surrogate='circular_shift' for stationary, regularly sampled dyad recordings.")
    if not isinstance(records, list) or not records or any(not isinstance(row, dict) for row in records):
        raise ValueError("Provide a list of dyads with two recordings and their timestamps.")
    count = positive_count(n_permutations, name="n_permutations")
    if positive_count(min_shift_samples, name="min_shift_samples") != 1:
        raise ValueError("Circular-shift inference requires the full cyclic shift group, including identity.")
    participants: set[str] = set()
    names, paired = [], []
    reference_channels: list[list[str]] = []
    reference_spacing = 0.0
    for row in records:
        ids = [row.get(name) for name in ("dyad_id", "participant_a", "participant_b")]
        if any(not isinstance(name, str) or not name.strip() for name in ids):
            raise ValueError("Each dyad and participant needs an explicit ID.")
        name, a_id, b_id = [item.strip() for item in ids]
        if name in names or a_id == b_id or participants.intersection((a_id, b_id)):
            raise ValueError("Dyads must have unique IDs and disjoint participants.")
        participants.update((a_id, b_id))
        names.append(name)
        a = varying_signals(np.asarray(row.get("a"), dtype=float), minimum_channels=1)
        b = varying_signals(np.asarray(row.get("b"), dtype=float), minimum_channels=1)
        t_a, t_b = (np.asarray(row.get(key), dtype=float) for key in ("time_a", "time_b"))
        if (
            a.shape[1] != b.shape[1]
            or t_a.shape != (a.shape[1],)
            or t_b.shape != t_a.shape
            or (not np.isfinite(t_a).all() or not np.isfinite(t_b).all())
        ):
            raise ValueError("A dyad requires matching timestamps and sample counts.")
        if any(not np.isfinite(float(t.max()) - float(t.min())) for t in (t_a, t_b)):
            raise ValueError("Dyad timestamp range is outside floating-point limits.")
        spacing = np.diff(t_a)
        if (
            np.any(spacing <= 0)
            or not np.allclose(spacing, spacing[0], rtol=1e-6, atol=0)
            or not np.allclose(
                t_a - t_a[0],
                t_b - t_b[0],
                rtol=1e-8,
                atol=1e-6 * spacing[0],
            )
            or abs(float(t_a[0]) - float(t_b[0])) > 1e-6 * spacing[0]
        ):
            raise ValueError("Dyad recordings must be aligned to the same regular sample grid.")
        channel_names = []
        for key, signal in (("channels_a", a), ("channels_b", b)):
            labels = row.get(key)
            if labels is None and len(records) == 1:
                labels = [str(index) for index in range(signal.shape[0])]
            if (
                not isinstance(labels, (list, tuple))
                or len(labels) != signal.shape[0]
                or any(not isinstance(label, str) or not label.strip() or label != label.strip() for label in labels)
                or len(set(labels)) != len(labels)
            ):
                raise ValueError("Provide unique ordered channels_a and channels_b identifiers for each dyad.")
            channel_names.append(list(labels))
        if not reference_channels:
            reference_channels, reference_spacing = channel_names, float(spacing[0])
        elif channel_names != reference_channels or not np.isclose(spacing[0], reference_spacing, rtol=1e-6, atol=0):
            raise ValueError("All dyads need the same ordered channels and sampling rate on each partner side.")
        scaled = scaled_signals(np.vstack((a, b)))
        scaled -= scaled[:, :1].copy()
        scaled -= scaled.mean(axis=1, keepdims=True)
        normalized = (scaled[: len(a)], scaled[len(a) :])
        paired.append(tuple(data / np.linalg.norm(data, axis=1, keepdims=True) for data in normalized))

    def matrices(shifts):
        return np.stack([a @ np.roll(b, shift, axis=1).T for (a, b), shift in zip(paired, shifts, strict=True)])

    def pooled(correlation):
        limit = 1 - 1e-12
        return np.arctanh(np.clip(correlation, -limit, limit)).mean(axis=0)

    observed = matrices([0] * len(paired))
    statistic = pooled(observed)
    lengths = [a.shape[1] for a, _ in paired]
    draws: Iterable[tuple[int, ...] | np.ndarray]
    if exact:
        if prod(lengths) > count:
            raise ValueError("The exact number of joint shifts exceeds n_permutations.")
        draws = product(*(range(n) for n in lengths))
    else:
        rng = np.random.default_rng(random_seed(random_state))
        draws = (rng.integers(0, lengths) for _ in range(count))
    null_max = np.asarray([np.abs(pooled(matrices(shifts))).max() for shifts in draws])
    correction = 0 if exact else 1
    threshold = np.abs(statistic)
    ties = np.isclose(null_max[:, None, None], threshold, atol=1e-12, rtol=1e-12)
    significance = ((np.sum((null_max[:, None, None] >= threshold) | ties, axis=0) + correction)
                    / (len(null_max) + correction))
    return {
        "inter_brain_matrix": np.tanh(statistic),
        "dyad_correlations": np.clip(observed, -1, 1),
        "dyad_ids": names,
        "channels_a": reference_channels[0],
        "channels_b": reference_channels[1],
        "p_fwer": significance,
        "permutation_count": len(null_max),
        "surrogate": surrogate,
        "exact": exact,
        "null_assumption": "regular aligned stationary recordings and independent dyads",
    }
