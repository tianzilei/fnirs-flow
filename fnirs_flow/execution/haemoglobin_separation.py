"""Paired HbO/HbR functional and systemic separation (Yamada et al., 2012)."""

from __future__ import annotations

from numbers import Real
from typing import Any

import numpy as np


def _paired_haemoglobin(recording: Any) -> tuple[np.ndarray, np.ndarray, list[str]]:
    if isinstance(recording, dict) and {"hbo", "hbr"} <= recording.keys():
        return np.asarray(recording["hbo"], dtype=float), np.asarray(recording["hbr"], dtype=float), []
    if not hasattr(recording, "get_channel_types"):
        raise ValueError("Yamada separation requires paired HbO and HbR channels.")
    pairs: dict[str, dict[str, int]] = {}
    for index, (name, chromophore) in enumerate(zip(recording.ch_names, recording.get_channel_types(), strict=True)):
        if chromophore in {"hbo", "hbr"}:
            pair = pairs.setdefault(name.rsplit(" ", 1)[0], {})
            if chromophore in pair:
                raise ValueError("Yamada separation requires one HbO and one HbR observation per channel pair.")
            pair[chromophore] = index
    if not pairs or any(set(pair) != {"hbo", "hbr"} for pair in pairs.values()):
        raise ValueError("Yamada separation requires paired HbO and HbR channels.")
    return (
        recording.get_data(picks=[pair["hbo"] for pair in pairs.values()]),
        recording.get_data(picks=[pair["hbr"] for pair in pairs.values()]),
        list(pairs),
    )


def _histogram_information(functional: np.ndarray, systemic: np.ndarray) -> float:
    bins = max(2, int(np.ceil(len(functional) ** (1 / 3))))
    limits = np.percentile(np.vstack((functional, systemic)), (0.5, 99.5), axis=1).T
    if np.any(limits[:, 0] == limits[:, 1]):
        return float("inf")
    counts, _, _ = np.histogram2d(functional, systemic, bins=bins, range=limits)
    total = counts.sum()
    if total < 2:
        return float("inf")
    expected = np.outer(counts.sum(axis=1), counts.sum(axis=0)) / total
    occupied = counts > 0
    information = np.sum(counts[occupied] * np.log(counts[occupied] / expected[occupied])) / total
    return float(information - (bins - 1) ** 2 / (2 * total))


def separate_haemoglobin(
    recording: Any, *, kf: float = -0.6, ks: float | None = None, step: float = 0.05
) -> dict[str, Any]:
    """Solve the two-component mixing equation with a fixed ratio or an MI grid estimate."""
    hbo, hbr, names = _paired_haemoglobin(recording)
    if hbo.ndim != 2 or hbo.shape != hbr.shape or hbo.shape[0] < 1 or hbo.shape[1] < 4:
        raise ValueError("Supply equally shaped HbO and HbR matrices with at least four samples per pair.")
    if not np.isfinite(hbo).all() or not np.isfinite(hbr).all():
        raise ValueError("Yamada separation requires finite HbO and HbR values.")
    ratios_and_bounds = [kf, step] + ([] if ks is None else [ks])
    if any(not isinstance(value, Real) or isinstance(value, bool) for value in ratios_and_bounds):
        raise ValueError("Yamada separation ratios and grid spacing must be numeric.")
    if not -1 < kf < 0 or not 0 < step <= 1 or (ks is not None and not 0 <= ks <= 1):
        raise ValueError("Yamada separation requires -1 < kf < 0, 0 <= ks <= 1 and 0 < step <= 1.")
    if ks is None and step < .001:
        raise ValueError("Use a grid step of at least 0.001 or supply the systemic ratio explicitly.")
    # Use the same power of two for both chromophores of a pair. The change
    # from the first sample can exceed the range of either final component.
    peak = np.maximum(np.max(np.abs(hbo), axis=1), np.max(np.abs(hbr), axis=1))
    exponent = np.frexp(peak)[1][:, None]
    hbo, hbr = np.ldexp(hbo, -exponent), np.ldexp(hbr, -exponent)
    hbo, hbr = hbo - hbo[:, :1], hbr - hbr[:, :1]
    if any(np.linalg.matrix_rank(pair) < 2 for pair in np.stack((hbo, hbr), axis=1)):
        raise ValueError("Yamada separation requires two identifiable HbO/HbR components per pair.")
    if ks is None:
        grid = np.append(np.arange(0, 1, step), 1.0)
        selected = []
        for oxy, deoxy in zip(hbo, hbr, strict=True):
            scores = []
            for ratio in grid:
                # Both components have the same denominator. Histogram
                # information is invariant to a common positive scale.
                scores.append(_histogram_information(ratio * oxy - deoxy, deoxy - kf * oxy))
            if not np.isfinite(scores).any():
                raise ValueError("Mutual information could not identify a systemic ratio.")
            selected.append(grid[int(np.argmin(scores))])
        ratios = np.asarray(selected)
    else:
        ratios = np.full(hbo.shape[0], ks)
    ratio_column = ratios[:, None]
    mantissa, power = np.frexp(ratio_column - kf)
    with np.errstate(over="ignore"):
        functional_hbo = np.ldexp((ratio_column * hbo - hbr) / mantissa, exponent - power)
        systemic_hbo = np.ldexp((hbr - kf * hbo) / mantissa, exponent - power)
    if not np.isfinite(functional_hbo).all() or not np.isfinite(systemic_hbo).all():
        raise ValueError("Haemoglobin components exceed numeric range.")
    return {
        "method": "yamada_2012",
        "channels": names,
        "kf": kf,
        "ks": ratios.tolist(),
        "ks_estimator": "histogram_mutual_information" if ks is None else "explicit",
        "functional": {"hbo": functional_hbo.tolist(), "hbr": (kf * functional_hbo).tolist()},
        "systemic": {"hbo": systemic_hbo.tolist(), "hbr": (ratios[:, None] * systemic_hbo).tolist()},
    }
