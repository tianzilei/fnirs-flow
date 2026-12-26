"""Reconcile NIRStar trigger frames with independent timing evidence."""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from .matlab_nirs import _conditions, _events, _evt, _mat, _pulses, _seconds


def reconcile_nirx(raw, header: Path, *, normalized_markers: bool = False):
    """Keep the MNE frame convention unless a companion uniquely resolves the origin."""
    import mne

    evt = header.with_suffix(".evt")
    triggers = _evt(evt) if evt.is_file() and not header.with_suffix(".tri").is_file() else []
    if not triggers:
        # MNE assigns an artificial one-second duration to hardware triggers.
        # Leave saturation spans, edge annotations and other labels intact.
        annotations = raw.annotations
        markers = []
        for i, label in enumerate(annotations.description):
            try:
                code = float(label)
            except ValueError:
                continue
            if not code.is_integer() or code < 0:
                continue
            frame = round((annotations.onset[i] - raw.first_time) * raw.info["sfreq"])
            if 0 <= frame < raw.n_times:
                markers.append((i, frame, int(code)))
        if markers:
            events, issues = _events(header, raw.times, [(frame, code) for _, frame, code in markers])
            for (index, _, _), event in zip(markers, events, strict=True):
                annotations.duration[index] = event["duration"]
            raw._fnirs_flow_native = {"events": events, "frame_base_verified": False, "review": issues}
        return raw
    nirs = header.with_suffix(".nirs")
    cond = header.parent / "Conditions" / f"{header.stem}_cond.dat"
    possible = [b for b in (0, 1) if all(0 <= i - b < raw.n_times for i, _ in triggers)]
    if nirs.is_file():
        mat = _mat(nirs, ["t", "s"])
        t = _seconds(mat.get("t"))
        edges = _pulses(mat.get("s"), len(t))
        if len(t) != raw.n_times or not np.allclose(t - t[0], raw.times, atol=1e-6, rtol=0):
            raise ValueError("NIRX_COMPANION: incompatible .nirs time grid")
        if edges:
            possible = [b for b in possible if [(i - b, code) for i, code in triggers] == edges]
    if len(possible) > 1 and cond.is_file():
        try:
            conditions = _conditions(cond)
        except (TypeError, ValueError, OverflowError):
            conditions = []
        if conditions and len(conditions) == len(triggers):
            verified = [b for b in possible if all(
                code == c and abs(raw.times[i - b] - onset) <= 0.050001
                for (i, code), (c, onset, _) in zip(triggers, conditions, strict=True)
            )]
            if verified:
                possible = verified
    if not possible:
        raise ValueError("NIRX_TRIGGER_CONFLICT: review native trigger codes or frame numbers")
    if len(possible) > 1:
        logging.getLogger(__name__).warning("Unverified NIRx frame origin, retaining the MNE frame convention")
    base = possible[0]
    events, issues = _events(header, raw.times, [(i - base, c) for i, c in triggers])
    if len(possible) > 1:
        issues.append("unverified_frame_origin")
    original = raw.annotations
    keep = [i for i, label in enumerate(original.description) if str(label).lower().startswith(("bad", "edge"))]
    # MNE stores existing onsets relative to the measurement origin, whereas
    # hardware frames in this recording are relative to the first sample.
    offset = raw.first_time if original.orig_time is not None else 0.0
    annotations = mne.Annotations(
        [e["onset"] + offset for e in events], [e["duration"] for e in events],
        [e["trial_type"] if normalized_markers else str(float(e["protocol_type"])) for e in events],
        orig_time=original.orig_time,
    )
    if keep:
        retained = original[np.array(keep)]
        if original.orig_time is None:
            retained.onset -= raw.first_time
        annotations += retained
    raw.set_annotations(annotations)
    raw._fnirs_flow_native = {"events": events, "frame_base": base,
                              "frame_base_verified": len(possible) == 1, "review": issues}
    return raw
