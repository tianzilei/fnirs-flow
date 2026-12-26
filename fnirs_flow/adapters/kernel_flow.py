"""Read the multi-block Kernel Flow Moments SNIRF export."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np


def _index(group, name, size):
    value = group[name][()]
    if not isinstance(value, np.integer) or not 1 <= value <= size:
        raise ValueError(f"Invalid one-based Kernel {name}")
    return int(value) - 1


def _order(group, orders):
    kind = group["dataType"][()]
    if kind == 1:
        return 0
    if kind != 301:
        raise ValueError("Expected Kernel intensity or time-domain moments")
    return orders[_index(group, "dataTypeIndex", len(orders))]


def _time_axis(block):
    values = np.asarray(block["time"][()], dtype=float).squeeze()
    if values.ndim != 1 or values.size < 2 or not np.isfinite(values).all():
        raise ValueError("Invalid Kernel time axis")
    return values


def read_kernel_flow(path: Path, moment_order: int = 0):
    """Select one moment. Only photon counts are CW-compatible intensities.

    Higher moments retain their exported units as MNE misc channels, preventing
    accidental intensity-to-OD conversion. Auxiliary sensor streams are excluded.
    """
    import h5py
    import mne

    if path.suffix.lower() != ".snirf":
        raise ValueError("Convert the recording to a Kernel Flow Moments SNIRF export first.")
    if type(moment_order) is not int or moment_order not in (0, 1, 2):
        raise ValueError("Kernel moment_order must be 0, 1 or 2")
    with h5py.File(path, "r") as file:
        groups = [file[k] for k in file if re.fullmatch(r"nirs\d*", k)]
        if len(groups) != 1:
            raise ValueError("Expected one Kernel recording")
        nirs = groups[0]
        probe, tags = nirs["probe"], nirs["metaDataTags"]
        if "momentOrders" not in probe or "sourceLabels" not in probe or "detectorLabels" not in probe:
            raise ValueError("Expected Kernel Flow Moments probe metadata")
        orders = probe["momentOrders"][:]
        if not np.array_equal(np.sort(orders), [0, 1, 2]):
            raise ValueError("Expected Kernel moment orders 0, 1, 2")
        scale = {"millimeter": 0.001, "mm": 0.001, "m": 1.0, "cm": 0.01}.get(tags["LengthUnit"].asstr()[()])
        if scale is None or tags["TimeUnit"].asstr()[()] not in {"s", "second"}:
            raise ValueError("Unsupported Kernel length or time units")
        positions = []
        for key, letter in (("source", "S"), ("detector", "D")):
            labels = probe[key + "Labels"].asstr()[:]
            pos = probe[key + "Pos3D"][:] * scale
            if (
                labels.ndim != 1
                or pos.shape != (len(labels), 3)
                or not np.isfinite(pos).all()
                or len(set(labels)) != len(labels)
                or not all(re.fullmatch(rf"M\d+{letter}\d+", label) for label in labels)
            ):
                raise ValueError(f"Invalid Kernel {key} labels or positions")
            positions.append(pos)
        sources, detectors = positions
        waves = probe["wavelengths"][:]
        if (waves.ndim != 1 or not waves.size or not np.isfinite(waves).all()
                or np.any(waves <= 0) or len(set(waves)) != len(waves)):
            raise ValueError("Invalid wavelengths")
        blocks = [nirs[k] for k in nirs if re.fullmatch(r"data\d+", k)]
        by_order = {_order(block["measurementList1"], orders): block for block in blocks}
        if len(blocks) != 3 or set(by_order) != {0, 1, 2}:
            raise ValueError("Expected three distinct Kernel moments")
        block = by_order[moment_order]
        times = _time_axis(block)
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            delta = np.diff(times)
            interval = (times[-1] - times[0]) / delta.size
            sfreq = 1 / interval
        if (
            not np.isfinite(sfreq) or sfreq <= 0
            or np.any(delta <= 0)
            or not np.allclose(delta, interval, rtol=1e-4, atol=0)
            or any(not np.array_equal(times, _time_axis(b)) for b in blocks)
        ):
            raise ValueError("Kernel moments require a shared, uniform time axis")
        data = block["dataTimeSeries"][:]
        lists = {k for k in block if re.fullmatch(r"measurementList\d+", k)}
        if (
            data.ndim != 2 or data.shape[0] != len(times) or not np.isrealobj(data)
            or not np.isfinite(data).all() or (moment_order == 0 and np.any(data < 0))
            or lists != {f"measurementList{i + 1}" for i in range(data.shape[1])}
        ):
            raise ValueError("Invalid Kernel measurement matrix")
        unit = ("dimensionless", "picosecond", "picosecond ** 2")[moment_order]
        names, locations = [], []
        for i in range(1, data.shape[1] + 1):
            item = block[f"measurementList{i}"]
            if _order(item, orders) != moment_order or item["dataUnit"].asstr()[()] != unit:
                raise ValueError("Inconsistent Kernel moment or units")
            s = _index(item, "sourceIndex", len(sources))
            d = _index(item, "detectorIndex", len(detectors))
            wave = waves[_index(item, "wavelengthIndex", len(waves))]
            label = np.format_float_positional(wave, trim="-")
            names.append(f"S{s + 1}_D{d + 1} {label}" + (f" M{moment_order}" if moment_order else ""))
            locations.append(np.r_[sources[s] / 2 + detectors[d] / 2, sources[s], detectors[d], wave])
        if not names or len(set(names)) != len(names):
            raise ValueError("Empty or duplicate Kernel measurements")
        info = mne.create_info(names, sfreq, "misc" if moment_order else "fnirs_cw_amplitude")
        info["description"] = f"Kernel Flow moment {moment_order} ({unit})"
        for channel, loc in zip(info["chs"], locations, strict=True):
            channel["loc"][:10] = loc
        raw = mne.io.RawArray(data.T, info, verbose=False)
        annotations: list[tuple[float, float, str]] = []
        for key in nirs:
            if re.fullmatch(r"stim\d+", key):
                stim = nirs[key]
                events = stim["data"][()]
                if events.ndim != 2 or events.shape[1] < 2:
                    raise ValueError("Expected Kernel stimulus onset and duration columns")
                # Extra vendor metadata columns may contain missing values.
                with np.errstate(over="ignore", invalid="ignore"):
                    onset = events[:, 0].astype(float) - times[0]
                    duration = events[:, 1].astype(float)
                    end = onset + duration
                if not np.isfinite([onset, duration, end]).all() or np.any(duration < 0):
                    raise ValueError("Invalid Kernel stimulus timing")
                label = stim["name"].asstr()[()]
                annotations.extend((t, d, label) for t, d in zip(onset, duration, strict=True))
        if annotations:
            raw.set_annotations(mne.Annotations(*zip(*annotations)))
        return raw
