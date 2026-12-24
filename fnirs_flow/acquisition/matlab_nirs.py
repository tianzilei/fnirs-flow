"""Read CW intensity in MATLAB/Homer .nirs files without guessing the instrument."""

from __future__ import annotations

import re
import warnings
from pathlib import Path
from typing import Any

import numpy as np

from .signals import OpticalSignal, file_hash


def _mat(path: Path, names: list[str]) -> dict[str, Any]:
    from scipy.io import loadmat
    from scipy.io.matlab import MatReadError

    try:
        return dict(loadmat(path, variable_names=names, simplify_cells=True, appendmat=False))
    except (MatReadError, NotImplementedError, OSError, TypeError, IndexError, ValueError) as exc:
        raise ValueError(f"NIRS_MATLAB_FORMAT: expected a pre-v7.3 MATLAB file with {names}") from exc


def _numeric(value: Any, field: str) -> np.ndarray:
    """Keep non-numeric MATLAB structures inside the per-file error boundary."""
    try:
        array = np.asarray(value)
        if array.dtype.kind not in "iuf":
            raise ValueError("expected real numeric data")
        return array.astype(float, copy=False)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field}: expected real numeric data") from exc


def _seconds(value: Any) -> np.ndarray:
    t = _numeric(value, "NIRS_TIME")
    if t.ndim != 1 or len(t) < 2 or not np.isfinite(t).all():
        raise ValueError("NIRS_TIME: expected a finite vector of sample times in seconds")
    step = (t[-1] - t[0]) / (len(t) - 1)
    if step <= 0 or not np.allclose(np.diff(t), step, rtol=1e-6, atol=1e-10):
        raise ValueError("NIRS_TIME: regularize nonuniform or nonmonotonic timestamps explicitly")
    return t


def _pulses(s: Any, n: int) -> list[tuple[int, int]]:
    if s is None or np.size(s) == 0:
        return []
    values = np.asarray(s)
    if values.ndim == 1:
        values = values[:, None]
    if values.ndim != 2 or len(values) != n or not np.isin(values, [0, 1]).all():
        raise ValueError("NIRS_MARKERS: expected binary samples by condition")
    edges = np.diff(values.astype(np.int8), axis=0, prepend=0)
    return [(int(i), int(col + 1)) for i, col in zip(*np.where(edges == 1), strict=True)]


def _evt(path: Path) -> list[tuple[int, int]]:
    bits = np.loadtxt(path, ndmin=2)
    if (bits.shape[1] < 2 or not np.isin(bits[:, 1:], [0, 1]).all()
            or not np.isfinite(bits[:, 0]).all() or np.any(bits[:, 0] % 1)):
        raise ValueError("NIRX_EVT: expected integer frames and binary trigger bits")
    return [(int(r[0]), sum(int(bit) << i for i, bit in enumerate(r[1:]))) for r in bits]


def _conditions(path: Path) -> list[tuple[int, float, float]]:
    events = _mat(path, ["events"]).get("events")
    if not isinstance(events, dict) or events.get("units") != "seconds":
        raise ValueError("NIRS_CONDITION_UNITS: expected seconds")
    if not {"names", "onsets", "durations"}.issubset(events):
        raise ValueError("NIRS_CONDITION_FORMAT: missing fields")
    fields = [np.atleast_1d(events[k]) for k in ("names", "onsets", "durations")]
    result = []
    for name, onset, duration in zip(*fields, strict=True):
        match = re.fullmatch(r"condition(\d+)", str(name), flags=re.I)
        if (not match or onset is None or duration is None
                or not np.isfinite([float(onset), float(duration)]).all() or float(duration) < 0):
            raise ValueError("NIRS_CONDITION_FORMAT: invalid condition name or timing")
        result.append((int(match[1]), float(onset), float(duration)))
    return result


def _events(path: Path, t: np.ndarray, pulses: list[tuple[int, int]]) -> tuple[list[dict], list[str]]:
    """Keep measured edges authoritative. Use sidecar durations only for unique matches."""
    issues: list[str] = []
    conditions = path.parent / "Conditions" / f"{path.stem}_cond.dat"
    for evt in (path.with_suffix(".evt"), conditions.with_name(path.stem + ".evt")):
        if not evt.is_file():
            continue
        try:
            bits = _evt(evt)
            if not any([(i + base, code) for i, code in pulses] == bits for base in (0, 1)):
                issues.append("trigger_conflict:" + evt.relative_to(path.parent).as_posix())
        except ValueError:
            issues.append("invalid_trigger_table:" + evt.relative_to(path.parent).as_posix())
    durations: dict[int, float] = {}
    if conditions.is_file():
        try:
            rows = _conditions(conditions)
            # NIRStar condition onsets can be rounded to one decimal place.
            for code, onset, duration in rows:
                matches = [k for k, (i, c) in enumerate(pulses)
                           if code == c and abs(float(t[i] - t[0]) - onset) <= 0.050001]
                if len(matches) != 1 or matches[0] in durations:
                    raise ValueError("NIRS_CONDITION_ALIGNMENT")
                durations[matches[0]] = duration
            if len(durations) != len(pulses):
                raise ValueError("NIRS_CONDITION_COUNT")
        except (TypeError, ValueError, OverflowError):
            durations.clear()
            issues.append("unverified_condition_table")
    # Marker edges are integer indices on the same regular grid used by
    # to_mne. Retain the measured clock separately, including its jitter.
    step = float(t[-1] - t[0]) / (len(t) - 1) if len(t) > 1 else 0.0
    records = []
    for k, (i, code) in enumerate(pulses):
        records.append({
            "sample": i, "onset": i * step, "raw_time_s": float(t[i]),
            "protocol_type": code, "trial_type": f"M{code}", "duration": durations.get(k, 0.0),
            "duration_basis": "condition_table" if k in durations else "point_only",
        })
    for issue in issues:
        warnings.warn(f"NIRS_EVENT_REVIEW: {issue}", RuntimeWarning, stacklevel=2)
    return records, issues


def matlab_events(path: Path) -> list[dict]:
    values = _mat(path, ["t", "s"])
    t = _seconds(values.get("t"))
    return _events(path, t, _pulses(values.get("s"), len(t)))[0]


def read_matlab_nirs(path: Path, *, position_unit: str | None = None) -> tuple[OpticalSignal, dict]:
    """Return time × pair × wavelength, with the original one-based identities."""
    path = Path(path)
    values = _mat(path, ["SD", "t", "d", "s"])
    probe = values.get("SD")
    if not isinstance(probe, dict):
        raise ValueError("NIRS_SD: missing probe structure")
    t = _seconds(values.get("t"))
    d = _numeric(values.get("d"), "NIRS_INTENSITY: d")
    m = _numeric(probe.get("MeasList"), "NIRS_MEASUREMENTS: SD.MeasList")
    wavelengths = _numeric(probe.get("Lambda"), "NIRS_WAVELENGTHS: SD.Lambda")
    if (d.ndim != 2 or len(d) != len(t) or not d.shape[1] or m.shape != (d.shape[1], 4)
            or not np.isfinite(m).all() or np.any(m % 1) or np.any(m < 1) or np.any(m[:, 2] != 1)):
        raise ValueError("NIRS_MEASUREMENTS: inconsistent d and SD.MeasList or non-CW measurements")
    if (wavelengths.ndim != 1 or len(wavelengths) < 2 or not np.isfinite(wavelengths).all()
            or np.any(wavelengths <= 0) or np.any(wavelengths % 1)
            or len(set(wavelengths)) != len(wavelengths) or np.any(m[:, 3] > len(wavelengths))):
        raise ValueError("NIRS_WAVELENGTHS: invalid wavelengths or wavelength indices")
    active = np.asarray(probe.get("MeasListAct", np.ones(len(m))))
    if active.shape != (len(m),) or not np.isin(active, [0, 1]).all():
        raise ValueError("NIRS_ACTIVE: expected binary flags per measurement")
    unit = str(position_unit or probe.get("SpatialUnit", "")).lower().strip()
    scale = {"m": 1000.0, "cm": 10.0, "mm": 1.0}.get(unit)
    if scale is None:
        raise ValueError("NIRS_SPATIAL_UNIT: specify m, cm or mm, do not infer probe scale")
    optodes = {}
    for col, label, field in ((0, "S", "SrcPos"), (1, "D", "DetPos")):
        xyz = np.atleast_2d(_numeric(probe.get(field), f"NIRS_GEOMETRY: SD.{field}"))
        if xyz.ndim != 2 or xyz.shape[1] not in (2, 3) or len(xyz) < m[:, col].max() or not np.isfinite(xyz).all():
            raise ValueError(f"NIRS_GEOMETRY: invalid {field}")
        if xyz.shape[1] == 2:
            xyz = np.column_stack((xyz, np.zeros(len(xyz))))
        optodes.update({f"{label}{i}": (p * scale).tolist() for i, p in enumerate(xyz, 1)})
    mapping = {(int(s), int(r), int(w)): i for i, (s, r, _, w) in enumerate(m) if active[i]}
    pairs = sorted({(s, r) for s, r, _ in mapping})
    if not pairs or len(mapping) != active.sum() or len(mapping) != len(pairs) * len(wavelengths):
        raise ValueError("NIRS_PAIRING: every active pair must have exactly one measurement per wavelength")
    waves = np.argsort(wavelengths)
    order = [[mapping[s, r, int(w + 1)] for w in waves] for s, r in pairs]
    channels = [
        {"channel_id": k, "source_id": f"S{s}", "detector_id": f"D{r}", "original_columns": order[k - 1]}
        for k, (s, r) in enumerate(pairs, 1)
    ]
    selected = d[:, order]
    if not np.isfinite(selected).all() or np.any(selected <= 0):
        raise ValueError("NIRS_INTENSITY: active CW data must be positive and finite")
    events, issues = _events(path, t, _pulses(values.get("s"), len(t)))
    signal = OpticalSignal(
        data=selected, time=t - t[0], channels=channels, wavelengths=wavelengths[waves], unit="a.u.",
        metadata={"events": events, "review": issues, "time_origin_s": float(t[0]),
                  "format": "matlab_nirs", "position_unit": unit, "source_sha256": file_hash(path)},
    )
    return signal, {"unit": "mm", "source_frame": "unknown", "optodes": optodes}
