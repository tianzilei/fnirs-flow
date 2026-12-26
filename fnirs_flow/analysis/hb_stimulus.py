"""Exploratory stimulus timing from paired haemoglobin, independent of event labels."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.analysis.hrf import canonical_hrf, stimulus_mass


def _center_scaled(values: np.ndarray) -> np.ndarray:
    """Remove the baseline after an exact binary rescaling, before squaring."""
    power = np.frexp(np.max(np.abs(values)))[1]
    scaled = np.ldexp(values, -power)
    relative = scaled - scaled[0]
    return np.asarray(relative - relative.mean())


def _scores(
    traces: np.ndarray, template: np.ndarray, *, projection_sd: np.ndarray | None = None,
) -> np.ndarray:
    """Detrended correlation and optional within-trace standardized template projection."""
    from scipy.signal import correlate

    size = template.size
    axis = np.linspace(-1, 1, size)
    axis /= np.linalg.norm(axis)
    target = template - template.mean()
    target -= axis * np.einsum("i,i->", axis, target)
    norm = np.linalg.norm(target)
    if norm < 1e-12:
        raise ValueError("HB_TEMPLATE: sampling rate does not resolve this HRF")
    target /= norm
    out = np.full((len(traces), traces.shape[1] - size + 1), np.nan)

    def running_sum(x):
        c = np.cumsum(np.r_[0.0, x])
        return c[size:] - c[:-size]

    for i, trace in enumerate(traces):
        finite = np.isfinite(trace)
        if not finite.any():
            continue
        centered = _center_scaled(trace[finite])
        sd = np.std(centered)
        if not np.isfinite(sd) or sd <= 0:
            continue
        x = np.zeros_like(trace, dtype=float)
        x[finite] = centered / sd
        energy = running_sum(x * x) - running_sum(x) ** 2 / size - correlate(x, axis, "valid") ** 2
        good = (energy > size * 1e-10) & (running_sum(~finite) == 0)
        projection = correlate(x, target, "valid")[good]
        out[i, good] = np.clip(projection / np.sqrt(energy[good]), -1, 1)
        if projection_sd is not None and projection.size > 1:
            scale = projection.std()
            if scale > 1e-12:
                projection_sd[i, good] = (projection - projection.mean()) / scale
    return out


def _cbsi_contrast(oxy: np.ndarray, deoxy: np.ndarray) -> np.ndarray:
    """Cui et al. (2010) contrast up to a positive scale and intercept per pair."""
    contrast = np.full_like(oxy, np.nan, dtype=float)
    for i, (o, r) in enumerate(zip(oxy, deoxy, strict=True)):
        valid = np.isfinite(o) & np.isfinite(r)
        if valid.sum() < 2:
            continue
        x, y = _center_scaled(o[valid]), _center_scaled(r[valid])
        sx, sy = x.std(), y.std()
        if min(sx, sy) > 0:
            contrast[i, valid] = x / sx - y / sy
    return contrast


def infer_hb_stimuli(
    hbo: np.ndarray, hbr: np.ndarray, sfreq: float, *, durations: tuple[float, ...] = (0.0,),
    hrf_model: str = "glover", polarity: str = "positive", min_score: float = 0.5,
    min_fraction: float = 0.5, min_separation_s: float = 10.0, baseline_s: float = 8.0,
    pair_names: list[str] | None = None,
    support_groups: list[list[int]] | None = None,
    score_mode: str = "paired", min_projection_sd: float = 1.5,
) -> list[dict[str, Any]]:
    """Rank fully observed HRF responses; no triggers or task schedules enter this estimator.

    Inputs are pairs × samples (or single traces). Scores are shape agreement, not
    probabilities or hypothesis tests. A zero duration models an impulse.
    The optional CBSI contrast requires independently direction-consistent traces.
    Its projection scale is descriptive, since sliding windows are autocorrelated.
    """
    from scipy.signal import fftconvolve, find_peaks

    o, r = (np.atleast_2d(np.asarray(a, dtype=float)) for a in (hbo, hbr))
    if o.shape != r.shape or o.ndim != 2 or not o.size:
        raise ValueError("HB_PAIRS: supply matching nonempty HbO and HbR matrices")
    names = pair_names if pair_names is not None else [str(i) for i in range(len(o))]
    if len(names) != len(o) or len(set(names)) != len(names):
        raise ValueError("HB_PAIRS: expected unique pair identities")
    if (not np.isfinite([sfreq, min_score, min_fraction, min_separation_s, baseline_s, *durations]).all()
            or not durations or min(durations) < 0 or sfreq <= 0 or not 0 < min_score <= 1
            or not 0 < min_fraction <= 1 or min_separation_s < 0 or baseline_s < 0
            or polarity not in {"positive", "negative", "either"} or score_mode not in ("paired", "cbsi")
            or isinstance(min_projection_sd, bool) or not isinstance(min_projection_sd, (int, float))
            or not np.isfinite(min_projection_sd) or min_projection_sd < 0):
        raise ValueError("HB_PARAMETERS: invalid HRF search settings")
    n = o.shape[1]
    if sfreq * 32 <= 1:
        raise ValueError("HB_TEMPLATE: sampling rate does not resolve this HRF")
    if (max(durations) + baseline_s + 32) * sfreq > n + 1:
        raise ValueError("HB_WINDOW: recording too short for this template and baseline")
    hrf = canonical_hrf(sfreq, hrf_model)
    if not np.isfinite(hrf).all() or np.max(hrf) <= 0:
        raise ValueError("HB_TEMPLATE: sampling rate does not resolve this HRF")
    groups = [list(range(len(o)))] if support_groups is None else support_groups
    for group in groups:
        if (not group or any(isinstance(i, bool) or not isinstance(i, (int, np.integer))
                             or not 0 <= i < len(o) for i in group)
                or len(group) != len(set(group))):
            raise ValueError("HB_PAIRS: invalid support groups")
    if not groups:
        raise ValueError("HB_PAIRS: invalid support groups")
    pre = round(baseline_s * sfreq)
    contrast = _cbsi_contrast(o, r) if score_mode == "cbsi" else None
    candidates: list[dict[str, Any]] = []
    for duration in sorted(set(durations)):
        t = np.arange(max(1, int(np.ceil(duration * sfreq)))) / sfreq
        mass = stimulus_mass(t, 0, duration, 1 / sfreq)
        template = np.r_[np.zeros(pre), fftconvolve(mass, hrf)]
        if template.size > n:
            raise ValueError("HB_WINDOW: recording too short for this template and baseline")
        oxy, deoxy = _scores(o, template), _scores(r, template)
        projection = joint = None
        if contrast is not None:
            projection = np.full_like(oxy, np.nan)
            joint = _scores(contrast, template, projection_sd=projection)
        for sign in ([1, -1] if polarity == "either" else [1 if polarity == "positive" else -1]):
            paired = np.minimum(sign * oxy, -sign * deoxy)
            if joint is None:
                per_pair = paired
                supporting = per_pair >= min_score
            else:
                # Check both measured directions before accepting a difference signal.
                per_pair = sign * joint
                supporting = (paired > 0) & (per_pair >= min_score)
                if min_projection_sd and projection is not None:
                    supporting &= sign * projection >= min_projection_sd
            # Compete across predefined groups before peak picking. Overlap never adds votes.
            votes = np.where(supporting, per_pair, 0.0)
            scores = np.zeros(per_pair.shape[1])
            winner = np.zeros(len(scores), dtype=int)
            for index, group in enumerate(groups):
                score = votes[group].mean(axis=0)
                sufficient = supporting[group].sum(axis=0) >= min_fraction * len(group)
                improve = sufficient & (score > scores)
                scores[improve] = score[improve]
                winner[improve] = index
            peaks, _ = find_peaks(np.r_[0.0, scores, 0.0])
            for p in peaks - 1:
                sample = int(p + pre)
                selected = np.asarray(groups[winner[p]], dtype=np.intp)
                ids = selected[supporting[selected, p]]
                candidates.append({
                    "origin": "hb_inferred", "sample": sample, "onset_s": sample / sfreq,
                    "template_duration_s": float(duration), "polarity": "positive" if sign == 1 else "negative",
                    "score": float(scores[p]), "hbo_r": float(np.median(oxy[ids, p])),
                    "hbr_r": float(np.median(deoxy[ids, p])), "pair_count": len(selected),
                    "evaluated_pairs": [names[i] for i in selected],
                    "support_count": len(ids), "support_pairs": [names[i] for i in ids],
                })
                if joint is not None and projection is not None:
                    candidates[-1]["contrast_r"] = float(np.median(joint[ids, p]))
                    strength = np.median(sign * projection[ids, p])
                    candidates[-1]["projection_sd"] = float(strength) if np.isfinite(strength) else None
    keep: list[dict[str, Any]] = []
    for row in sorted(candidates, key=lambda c: -c["score"]):
        if all(abs(row["sample"] - prev["sample"]) >= max(1, min_separation_s * sfreq) for prev in keep):
            keep.append(row)
    return sorted(keep, key=lambda c: c["sample"])


def match_onsets(targets, predictions, tolerance: float) -> list[float]:
    """Return signed timing errors, maximizing matches then minimizing total absolute error."""
    from scipy.optimize import linear_sum_assignment

    targets = np.asarray(targets, dtype=float)
    predictions = np.asarray(predictions, dtype=float)
    if (not np.isfinite(tolerance) or tolerance < 0
            or any(v.ndim != 1 or not np.isfinite(v).all() for v in (targets, predictions))):
        raise ValueError("Provide finite onset vectors and a finite nonnegative tolerance.")
    # Overflowing distances exceed every finite tolerance. Scale valid
    # assignment costs so a forbidden edge costs more than all matches.
    with np.errstate(over="ignore"):
        errors = np.subtract.outer(predictions, targets)
    distance = np.abs(errors)
    valid = distance <= tolerance
    largest = np.max(distance, where=valid, initial=0.0)
    costs = np.ldexp(np.where(valid, distance, 0.0), -np.frexp(largest)[1])
    i, j = linear_sum_assignment(np.where(valid, costs, min(distance.shape) + 1))
    return [float(error) for error in errors[i, j][distance[i, j] <= tolerance]]
