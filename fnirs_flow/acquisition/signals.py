"""Lossless optical samples and independently composable preparation steps."""

from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np


@dataclass
class OpticalSignal:
    """Time by original source-detector pair by wavelength/species."""

    data: np.ndarray
    time: np.ndarray
    channels: list[dict[str, Any]]
    wavelengths: np.ndarray
    stage: str = "raw"
    unit: str = "ADC counts"
    dark: np.ndarray | None = None
    flags: np.ndarray | None = None
    marks: np.ndarray | None = None
    errors: np.ndarray | None = None
    header: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if self.data.ndim != 3 or not self.data.size or self.data.shape[:2] != (len(self.time), len(self.channels)):
            raise ValueError("SIGNAL_SHAPE: expected time by pair by measurement")
        if (np.ndim(self.time) != 1 or len(self.time) < 2 or not np.isfinite(self.time).all()
                or np.any(np.asarray(self.time)[1:] <= np.asarray(self.time)[:-1])):
            raise ValueError("SIGNAL_TIME: finite, strictly increasing timestamps are required")
        if self.stage in {"raw", "dark_corrected", "optical_density"}:
            if (np.shape(self.wavelengths) != (self.data.shape[2],) or not np.isfinite(self.wavelengths).all()
                    or np.any(np.asarray(self.wavelengths) <= 0)
                    or np.unique(self.wavelengths).size != self.data.shape[2]):
                raise ValueError("SIGNAL_WAVELENGTHS: measurement dimension differs")
        ids = [row["channel_id"] for row in self.channels]
        if len(set(ids)) != len(ids):
            raise ValueError("SIGNAL_CHANNEL_IDS: duplicate original channel IDs")
        if self.dark is not None and self.dark.shape != self.data.shape[:2]:
            raise ValueError("DARK_ALIGNMENT: dark samples do not match the signal")
        for name in ("flags", "marks", "errors"):
            values = getattr(self, name)
            if values is not None and values.shape != (len(self.time),):
                raise ValueError(f"RECORD_ALIGNMENT: {name} must contain one value per sample")


def file_hash(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def read_omm(path: str | Path, *, sidecar_policy="auto", event_time_source="ext", **paths) -> OpticalSignal:
    from ._omm.raw_omm import read_raw_omm

    source = Path(path)
    if sidecar_policy not in {"auto", "explicit", "none"} or event_time_source not in {"ext", "flags", "none"}:
        raise ValueError("OMM_OPTIONS: unsupported sidecar or event-time policy")
    recording = read_raw_omm(source)
    r = recording.records
    channels = [
        {"channel_id": i + 1, "source_id": f"T{int(row['Transmit'])}", "detector_id": f"R{int(row['Recieve'])}"}
        for i, row in enumerate(recording.channels)
    ]
    metadata: dict[str, Any] = {
        "source_sha256": file_hash(source),
        "format": "omm_11",
        "history": ["omm_reader"],
        "dark_correction_applied": False,
        "events": [],
        "marker_transitions": [],
        "sidecars": {},
    }
    time = r["time"].astype("f8")
    for index in np.flatnonzero(np.diff(r["mark_count"]) != 0) + 1:
        metadata["marker_transitions"].append(
            {"sample": int(index), "onset": float(time[index]), "count": int(r["mark_count"][index])}
        )
    peers: dict[str, Path] = {}
    for kind in ("ext", "pat", "csv", "inf"):
        explicit = paths.get(f"{kind}_path")
        if explicit:
            peers[kind] = Path(explicit)
        elif sidecar_policy == "auto" and kind != "inf":
            matches = [
                p
                for p in source.parent.iterdir()
                if p.is_file()
                and not p.name.startswith("._")
                and p.stem.casefold() == source.stem.casefold()
                and p.suffix.casefold() == f".{kind}"
            ]
            if len(matches) > 1:
                raise ValueError(f"SIDECAR_AMBIGUOUS: {kind}")
            if matches:
                peers[kind] = matches[0]
    if sidecar_policy == "none" and peers:
        raise ValueError("SIDECAR_POLICY: none cannot be combined with explicit sidecars")
    ext = None
    for kind, peer in peers.items():
        metadata["sidecars"][kind] = {"sha256": file_hash(peer)}
        if kind == "ext":
            from ._omm.ext_parser import read_ext

            ext = read_ext(peer)
            events = [s["value"] for s in ext["segments"] if s["name"] == "event"]
            metadata["protocol_events"] = [
                {
                    "onset": float(e["Event Time"]),
                    "duration": float(e["Exp. time"]["Task"]),
                    "protocol_type": int(e["Task Type"]),
                }
                for e in events
            ]
            for event in metadata["protocol_events"]:
                if event["duration"] < 0 or not math.isfinite(event["onset"] + event["duration"]):
                    raise ValueError("EVENT_TIMING: expected finite event bounds and non-negative durations")
        elif kind == "pat":
            from ._omm.pat_csv import parse_pat

            # Validate the file, retaining its identity without exporting identifiers.
            parse_pat(peer)
        elif kind == "csv":
            from ._omm.pat_csv import parse_event_csv

            parse_event_csv(peer)
        else:  # inf is the only remaining member of the fixed sidecar list
            from ._omm.read_inf import read_inf

            condition = read_inf(peer)
            base = next(s["value"] for s in condition["segments"] if s["name"] == "base_header")
            if base["Measure Condition"] != recording.header["Measure Condition"]:
                raise ValueError("INF_CONFIGURATION_MISMATCH: recorded acquisition settings differ")
    if ext is not None and "csv" in peers:
        from ._omm.pat_csv import compare_csv_to_ext, parse_event_csv

        compared = compare_csv_to_ext(
            parse_event_csv(peers["csv"]),
            peers["ext"],
            event_offset=ext["header_bytes"],
            record_count=ext["event_count"],
        )
        if not compared["all_equal_at_csv_precision"]:
            raise ValueError("EVENT_SIDECAR_MISMATCH: EXT and CSV disagree")
    if event_time_source == "ext":
        metadata["events"] = metadata.get("protocol_events", [])
    elif event_time_source == "flags":
        from ._omm.omm_to_nirs_spm import task_flags

        metadata["events"] = [
            {"onset": float(time[i]), "duration": 0.0, "protocol_type": "recorded_task_flag"}
            for i in np.flatnonzero(task_flags(r["flag"]))
        ]
    metadata["event_time_source"] = event_time_source
    # Full header layout is independent of Hb profile restrictions.
    from ._omm.omm_full_header import layout_summary, read_full_header
    from ._omm.recover_grid_layout import recover_grid_layout

    layout = layout_summary(read_full_header(source))
    relative = recover_grid_layout(layout)
    metadata["relative_layout"] = relative
    components = relative.get("components", [relative])
    for component in components:
        for row in component.get("channel_edges", []):
            for channel in channels:
                if channel["channel_id"] == row.get("channel"):
                    channel["map_id"] = component["map_name"]
    return OpticalSignal(
        r["adc"][:, :, 1:].astype("i2"),
        time,
        channels,
        recording.wavelengths.copy(),
        dark=r["adc"][:, :, 0].astype("i2"),
        flags=r["flag"].copy(),
        marks=r["mark_count"].copy(),
        errors=r["error"].copy(),
        header=recording.header,
        metadata=metadata,
    )


def dark_correct(signal: OpticalSignal) -> OpticalSignal:
    if signal.stage != "raw" or signal.metadata.get("dark_correction_applied"):
        raise ValueError("DARK_ALREADY_APPLIED: requires uncorrected intensity")
    if signal.dark is None:
        raise ValueError("DARK_MISSING: aligned dark samples are required")
    # Preserve fractional dark readings and widen before subtracting integer ADC values.
    dtype = "f8"
    if signal.data.dtype.kind in "iu" and signal.dark.dtype.kind in "iu":
        width = max(signal.data.itemsize, signal.dark.itemsize)
        dtype = "i4" if width <= 2 else "i8"
        if width == 8:
            bounds = np.iinfo(np.int64)
            if (int(signal.data.min()) - int(signal.dark.max()) < bounds.min
                    or int(signal.data.max()) - int(signal.dark.min()) > bounds.max
                    or max(int(signal.data.max()), int(signal.dark.max())) > bounds.max):
                raise ValueError("DARK_RANGE: integer subtraction exceeds the supported range")
    data = signal.data.astype(dtype) - signal.dark.astype(dtype)[:, :, None]
    metadata = deepcopy(signal.metadata)
    metadata.update(dark_correction_applied=True, history=[*metadata.get("history", []), "dark_current_correction"])
    return replace(signal, data=data, stage="dark_corrected", metadata=metadata)


def validity(signal: OpticalSignal) -> dict:
    if signal.stage not in {"raw", "dark_corrected"}:
        raise ValueError("INTENSITY_REQUIRED: validity checks require intensity")
    finite = np.isfinite(signal.data)
    good = finite & (signal.data > 0)
    minima = np.where(finite, signal.data, np.inf).min(axis=0)
    return {
        "source_sha256": signal.metadata.get("source_sha256"),
        "data_sha256": hashlib.sha256(signal.data.tobytes()).hexdigest(),
        "stage": signal.stage,
        "channel_ids": [c["channel_id"] for c in signal.channels],
        "keep_pairs": good.all(axis=(0, 2)).tolist(),
        "nonpositive_counts": ((signal.data <= 0) & finite).sum(axis=0).tolist(),
        "nonfinite_counts": (~finite).sum(axis=0).tolist(),
        "minimum": [[float(value) if np.isfinite(value) else None for value in row] for row in minima],
    }


def select(signal: OpticalSignal, *, report=None, include_channels=None, exclude_channels=None) -> OpticalSignal:
    ids = [c["channel_id"] for c in signal.channels]
    include = set(ids if not include_channels else include_channels)
    exclude = set(exclude_channels or [])
    if (include | exclude) - set(ids):
        raise ValueError("CHANNEL_SELECTION_UNKNOWN_ID")
    keep = np.array([i in include and i not in exclude for i in ids])
    if report is not None:
        if (
            report["channel_ids"] != ids
            or report["stage"] != signal.stage
            or report.get("source_sha256") != signal.metadata.get("source_sha256")
            or report.get("data_sha256") != hashlib.sha256(signal.data.tobytes()).hexdigest()
        ):
            raise ValueError("CHANNEL_MASK_INPUT_MISMATCH")
        mask = np.asarray(report["keep_pairs"])
        if mask.shape != keep.shape or mask.dtype.kind != "b":
            raise ValueError("CHANNEL_MASK_INPUT_MISMATCH: one boolean per channel is required")
        keep &= mask
    if not keep.any():
        raise ValueError("CHANNEL_SELECTION_EMPTY")
    meta = deepcopy(signal.metadata)
    meta["history"] = [*meta.get("history", []), "select_channels"]
    meta["selected_original_channel_ids"] = [c["channel_id"] for c, good in zip(signal.channels, keep) if good]
    return replace(
        signal,
        data=signal.data[:, keep, :].copy(),
        channels=[deepcopy(c) for c, ok in zip(signal.channels, keep) if ok],
        dark=None if signal.dark is None else signal.dark[:, keep].copy(),
        metadata=meta,
    )


def native_hb(signal: OpticalSignal) -> OpticalSignal:
    from ._omm.omm_to_nirs_spm import _header_profile, hb_coefficients, supported_record_flag, vendor_round

    if signal.stage != "dark_corrected" or signal.metadata.get("history") != ["omm_reader", "dark_current_correction"]:
        raise ValueError("NATIVE_PROFILE_INPUT: requires the full, unprocessed dark-corrected acquisition")
    nch, _, _ = _header_profile(signal.header)
    if nch != len(signal.channels) or not np.array_equal(signal.wavelengths, [780.0, 805.0, 830.0]):
        raise ValueError("NATIVE_PROFILE_CHANNELS")
    if (
        signal.flags is None
        or signal.flags[0] != 0xA
        or np.count_nonzero(signal.flags == 0xA) != 1
        or not np.all([supported_record_flag(int(v)) for v in signal.flags])
        or signal.marks is None
        or np.any(signal.marks)
        or signal.errors is None
        or np.any(signal.errors)
        or not np.allclose(np.diff(signal.time), 0.051, atol=1e-9, rtol=0)
    ):
        raise ValueError("NATIVE_PROFILE_RECORDS: unsupported flags, zero resets, errors or timing")
    schema = json.loads(Path(__file__).with_name("_omm").joinpath("vendor_schema.json").read_text())
    k = hb_coefficients(schema)
    values = signal.data.astype("f8")
    a = 4.515436681142 - np.log10(np.maximum(values, 1))
    a[values < 0] = 4.515
    absolute = ((a[:, :, :1] * k[0] + a[:, :, 1:2] * k[1]) + a[:, :, 2:3] * k[2]).astype("f4")
    starts = [int(i) for i in np.flatnonzero(np.isin(np.asarray(signal.flags), [0xA, 0x2]))]
    # The verified profile above requires flag 0xA at sample zero.
    relative = absolute.copy()
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(relative)
        relative[start:end] = absolute[start:end] - absolute[start]
    hb = vendor_round((relative - relative[:1]).astype("f4"), 6)
    meta = deepcopy(signal.metadata)
    meta.update(
        history=[*meta["history"], "shimadzu_native_hb"],
        quantity="delta_concentration_pathlength",
        species=["HbO", "HbR", "HbT"],
        decimal_places=6,
        nonpositive_counts=(values <= 0).sum(axis=0).tolist(),
        native_profile="shimadzu_formula_1_verified",
    )
    return replace(signal, data=hb, stage="native_hb", unit="mM cm", metadata=meta)


def optode_labels(signal: OpticalSignal, geometry=None) -> tuple[list[str], list[str]]:
    """Use the full numeric probe table where available, even for inactive optodes."""
    import re

    def labels(role, prefix):
        used = {c[role] for c in signal.channels}
        candidates = used | {name for name in (geometry or {}).get("optodes", {})
                             if re.fullmatch(prefix + r"[0-9]+", name)}
        if all(re.fullmatch(prefix + r"[0-9]+", name) for name in candidates):
            ordered = sorted(candidates, key=lambda name: int(name[1:]))
            if all(int(name[1:]) == i for i, name in enumerate(ordered, 1)):
                return ordered
            raise ValueError("OPTICAL_PROBE_INDEX: provide a complete numbered probe table, including unused optodes")
        return sorted(used)

    return labels("source_id", "S"), labels("detector_id", "D")


def acquisition_events(signal: OpticalSignal) -> list[tuple[float, float, str]]:
    """Validate events on the acquisition clock before writing or projecting them."""
    if signal.metadata.get("event_time_source") == "none":
        return []
    result = []
    for event in signal.metadata.get("events", []):
        try:
            onset, duration = float(event["onset"]), float(event["duration"])
            label = event["trial_type"] if "trial_type" in event else f"protocol_type_{event['protocol_type']}"
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("ACQUISITION_EVENT: expected onset, duration and trial or protocol type") from exc
        if not np.isfinite([onset, duration, onset + duration]).all() or duration < 0:
            raise ValueError("ACQUISITION_EVENT: invalid onset or duration")
        if label is None or not str(label).strip() or "\x00" in str(label):
            raise ValueError("ACQUISITION_EVENT: invalid event label")
        result.append((onset, duration, str(label)))
    return result


def to_mne(signal: OpticalSignal, geometry=None, *, track_acquisition=True):
    import mne
    from mne._fiff.constants import FIFF

    if signal.stage not in {"raw", "dark_corrected", "optical_density"}:
        raise ValueError("MNE_INPUT_STAGE: concentration-pathlength data require a distinct contract")
    dt = np.diff(signal.time)
    if not np.allclose(dt, np.mean(dt), rtol=1e-6, atol=1e-8):
        raise ValueError("MNE_NONUNIFORM_TIME: explicit regularization is required")
    if not np.isfinite(signal.data).all() or (signal.stage != "optical_density" and np.any(signal.data <= 0)):
        raise ValueError("MNE_INTENSITY_INVALID: select or explicitly repair invalid pairs upstream")
    sources, detectors = optode_labels(signal, geometry)
    names = [
        f"S{sources.index(c['source_id']) + 1}_D{detectors.index(c['detector_id']) + 1} {w:g}"
        for c in signal.channels
        for w in signal.wavelengths
    ]
    kind = "fnirs_od" if signal.stage == "optical_density" else "fnirs_cw_amplitude"
    info = mne.create_info(names, 1 / float(np.mean(dt)), ch_types=kind)
    mapping: list[dict[str, Any]] = []
    for channel in signal.channels:
        for wave in signal.wavelengths:
            i = len(mapping)
            info["chs"][i]["loc"][:] = np.nan
            info["chs"][i]["loc"][9] = wave
            info["chs"][i]["unit"] = FIFF.FIFF_UNIT_NONE
            if geometry:
                optodes = geometry.get("optodes", {})
                source = optodes.get(channel["source_id"])
                detector = optodes.get(channel["detector_id"])
                if source is not None and detector is not None:
                    info["chs"][i]["loc"][3:6] = np.asarray(source) / 1000
                    info["chs"][i]["loc"][6:9] = np.asarray(detector) / 1000
                    info["chs"][i]["loc"][:3] = (np.asarray(source) + detector) / 2000
                    info["chs"][i]["coord_frame"] = FIFF.FIFFV_COORD_UNKNOWN
            mapping.append({**channel, "wavelength": float(wave), "name": names[i]})
    raw = mne.io.RawArray(signal.data.reshape(len(signal.time), -1).T.astype("f8"), info, verbose=False)
    events = acquisition_events(signal)
    if events:
        annotations = mne.Annotations(
            onset=[onset - signal.time[0] for onset, _, _ in events],
            duration=[duration for _, duration, _ in events],
            description=[label for _, _, label in events],
        )
        # A protocol can extend past the recording. Keep the full protocol in
        # provenance and annotate only its intersection with recorded data.
        annotations.crop(0, raw.times[-1] + 1 / raw.info["sfreq"], emit_warning=False)
        raw.set_annotations(annotations)
    if not track_acquisition:
        return raw
    raw._fnirs_flow_acquisition = {
        "mapping": mapping,
        "metadata": deepcopy(signal.metadata),
        "geometry": geometry,
        "time": signal.time.copy(),
        "sample_first_samp": raw.first_samp,
        "sample_sfreq": raw.info["sfreq"],
        **{name: None if getattr(signal, name) is None else getattr(signal, name).copy()
           for name in ("flags", "marks", "errors")},
        "stage": signal.stage,
    }
    return raw


def aligned_acquisition_samples(raw, provenance):
    """Slice original acquisition records for an unchanged MNE sample grid.

    Cropping preserves the sampling grid. Resampling needs an explicit policy
    for categorical record flags, so reject stale records rather than guessing.
    """
    time = np.asarray(provenance["time"])
    frequency = provenance.get("sample_sfreq", 1 / float(np.mean(np.diff(time))))
    start = raw.first_samp - provenance.get("sample_first_samp", 0)
    stop = start + raw.n_times
    if not np.isclose(raw.info["sfreq"], frequency, rtol=1e-9, atol=0) or start < 0 or stop > len(time):
        raise ValueError("ACQUISITION_SAMPLE_ALIGNMENT: realign acquisition records after changing the sample grid")
    result = {"time": time[start:stop].copy()}
    for name in ("flags", "marks", "errors"):
        values = provenance.get(name)
        if values is not None:
            values = np.asarray(values)
            if values.shape != time.shape:
                raise ValueError(f"RECORD_ALIGNMENT: {name} does not match acquisition time")
        result[name] = None if values is None else values[start:stop].copy()
    return result
