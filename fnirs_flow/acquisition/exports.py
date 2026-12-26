"""Explicit interchange writers; all processing precedes serialization."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .signals import OpticalSignal, acquisition_events, aligned_acquisition_samples, optode_labels


def write_snirf(
    signal: OpticalSignal, path, *, geometry=None, include_dark_aux=True, include_events=True, length_unit="mm"
):
    import h5py  # type: ignore[import-untyped]

    if signal.stage not in {"raw", "dark_corrected"}:
        raise ValueError("SNIRF_INTENSITY_STAGE_REQUIRED")
    if length_unit not in {"mm", "m"}:
        raise ValueError("SNIRF_LENGTH_UNIT: expected mm or m")
    geometry = geometry or {}
    if geometry.get("unit", "mm") != "mm":
        raise ValueError("SNIRF_GEOMETRY_UNIT: geometry coordinates must be in mm")
    frame = geometry.get("source_frame", "unknown")
    if frame not in {"head", "unknown", "device", "brainstorm_scs"}:
        raise ValueError(f"SNIRF_COORDINATE_FRAME_UNSUPPORTED: {frame}")
    scale = 1.0 if length_unit == "mm" else 0.001
    from .geometry import reference_label

    landmarks = {}
    for label, reference in geometry.get("references", {}).items():
        canonical = reference_label(label)
        if canonical in landmarks:
            raise ValueError(f"SNIRF_DUPLICATE_LANDMARK: {canonical}")
        position = np.asarray(reference["xyz_mm"], dtype=float)
        if position.shape != (3,) or not np.isfinite(position).all():
            raise ValueError(f"SNIRF_LANDMARK_POSITION: {label}")
        landmarks[canonical] = position * scale
    events = acquisition_events(signal) if include_events else []
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    sources, detectors = optode_labels(signal, geometry)

    def string(group, name, value):
        group.create_dataset(name, data=str(value), dtype=h5py.string_dtype("utf-8"))

    with h5py.File(target, "x") as h:
        string(h, "formatVersion", "1.1")
        nirs = h.create_group("nirs")
        meta = nirs.create_group("metaDataTags")
        values = {
            "SubjectID": "anonymous",
            "MeasurementDate": "unknown",
            "MeasurementTime": "unknown",
            "LengthUnit": length_unit,
            "TimeUnit": "s",
            "FrequencyUnit": "Hz",
            "OMMSignalUnit": signal.unit,
            "GeometryStatus": "physical" if geometry.get("optodes") else "unknown",
            "GeometryCoordinateFrame": frame,
            "AcquisitionStage": signal.stage,
            "SourceSHA256": signal.metadata.get("source_sha256", ""),
            "DarkCorrectionApplied": str(bool(signal.metadata.get("dark_correction_applied"))).lower(),
            "OriginalMeasurementMappingJSON": json.dumps(signal.channels),
            "PhysicalGeometryJSON": json.dumps(geometry) if geometry else "unknown",
        }
        for name, value in values.items():
            string(meta, name, value)
        meta.create_dataset("MNE_coordFrame", data=np.array([4 if frame == "head" else 0], dtype="i4"))
        probe = nirs.create_group("probe")
        probe.create_dataset("wavelengths", data=signal.wavelengths.astype("f8"))
        for role, labels in (("source", sources), ("detector", detectors)):
            positions = np.asarray(
                [geometry.get("optodes", {}).get(label, [np.nan] * 3) for label in labels], dtype=float
            ) * scale
            probe.create_dataset(f"{role}Pos3D", data=positions)
            probe.create_dataset(f"{role}Labels", data=np.asarray(labels, dtype=h5py.string_dtype("utf-8")))
        if landmarks:
            probe.create_dataset("landmarkPos3D", data=np.asarray(list(landmarks.values()), dtype="f8"))
            probe.create_dataset(
                "landmarkLabels", data=np.asarray(list(landmarks), dtype=h5py.string_dtype("utf-8"))
            )
        data = nirs.create_group("data1")
        data.create_dataset("time", data=signal.time.astype("f8"))
        data.create_dataset("dataTimeSeries", data=signal.data.reshape(len(signal.time), -1).astype("f8"))
        index = 0
        for channel in signal.channels:
            for wave in range(len(signal.wavelengths)):
                index += 1
                measurement = data.create_group(f"measurementList{index}")
                for key, value in {
                    "sourceIndex": sources.index(channel["source_id"]) + 1,
                    "detectorIndex": detectors.index(channel["detector_id"]) + 1,
                    "wavelengthIndex": wave + 1,
                    "dataType": 1,
                    "dataTypeIndex": 1,
                }.items():
                    measurement.create_dataset(key, data=np.int32(value))
        if include_dark_aux and signal.dark is not None:
            aux = nirs.create_group("aux1")
            string(aux, "name", "Dark_ADC_counts")
            aux.create_dataset("dataTimeSeries", data=signal.dark.astype("f8"))
            aux.create_dataset("time", data=signal.time.astype("f8"))
        for index, kind in enumerate(sorted({label for _, _, label in events}), start=1):
            stim = nirs.create_group(f"stim{index}")
            string(stim, "name", kind)
            stim.create_dataset(
                "data", data=np.array([[t, d, 1.0] for t, d, label in events if label == kind])
            )
    return target


def hb_from_mne(raw):
    provenance = getattr(raw, "_fnirs_flow_acquisition", None)
    if provenance is None or set(raw.get_channel_types()) - {"hbo", "hbr"}:
        raise ValueError("HB_EXPORT_MAPPING_REQUIRED")
    channels = list(
        {
            row["channel_id"]: {k: v for k, v in row.items() if k not in {"name", "wavelength"}}
            for row in provenance["mapping"]
        }.values()
    )
    values = []
    for channel in channels:
        original = next(row for row in provenance["mapping"] if row["channel_id"] == channel["channel_id"])
        prefix = original["name"].split()[0]
        values.append(np.stack([raw.get_data(picks=[f"{prefix} {kind}"])[0] for kind in ("hbo", "hbr")], axis=-1))
    data = np.stack(values, axis=1)
    records = aligned_acquisition_samples(raw, provenance)
    return OpticalSignal(
        data,
        records.pop("time"),
        channels,
        np.array([]),
        stage="concentration",
        unit="mol/L",
        **records,
        metadata={
            **provenance["metadata"],
            "quantity": "delta_concentration",
            "species": ["HbO", "HbR"],
            "geometry": provenance.get("geometry"),
            "pathlength": provenance.get("pathlength"),
        },
    )


def write_nirs_spm(signal, directory, *, formats=None):
    from scipy.io import savemat

    from ._omm.omm_to_nirs_spm import task_flags, vendor_round

    if not isinstance(signal, OpticalSignal):
        signal = hb_from_mne(signal)
    if (signal.stage not in {"native_hb", "concentration"} or signal.data.dtype.kind not in "iuf"
            or not np.isfinite(signal.data).all()):
        raise ValueError("HB_EXPORT_QUANTITY: finite concentration or native pathlength data required")
    formats = ["mat", "txt"] if formats is None else formats
    if not formats or set(formats) - {"mat", "txt"}:
        raise ValueError("NIRS_SPM_EXPORT_FORMAT")
    out = Path(directory)
    paths = [out / f"nirs_data.{kind}" for kind in formats] + [out / "hb_metadata.json"]
    if any(p.exists() or p.is_symlink() for p in paths):
        raise FileExistsError("NIRS-SPM output already exists")
    native = signal.stage == "native_hb"
    species = ["HbO", "HbR", "HbT"] if native else ["HbO", "HbR"]
    if signal.data.shape[-1] != len(species) or list(signal.metadata.get("species", species)) != species:
        raise ValueError("HB_EXPORT_SPECIES: expected ordered " + ", ".join(species))
    # NIRS-SPM uses one rate for the entire matrix. Validate the exported
    # timestamps, including the native profile's millisecond quantization.
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        time = vendor_round(signal.time, 3) if native else np.asarray(signal.time, dtype="f8")
        dt = np.diff(time)
        step = np.mean(dt)
        fs = float(1 / step)
    if (not np.isfinite(fs) or fs <= 0 or np.any(dt <= 0)
            or not np.allclose(dt, step, rtol=1e-6, atol=0)):
        raise ValueError("HB_EXPORT_TIME: a regular, representable sampling rate is required")
    task = task_flags(signal.flags).astype("f8") if signal.flags is not None else np.zeros(len(time))
    with np.errstate(over="ignore", invalid="ignore"):
        values = np.asarray(signal.data, dtype="f8")
        hbo, hbr = values[:, :, 0], values[:, :, 1]
        total = values[:, :, 2] if native else hbo + hbr
    if not np.isfinite(total).all() or not np.isfinite(values).all():
        raise ValueError("HB_EXPORT_TOTAL: result outside finite double precision range")
    out.mkdir(parents=True, exist_ok=True)
    data = {
        "oxyData": hbo,
        "dxyData": hbr,
        "tHbData": total,
        "fs": fs,
        "nch": float(len(signal.channels)),
    }
    if "mat" in formats:
        savemat(
            out / "nirs_data.mat",
            {
                "nirs_data": data,
                "time": time[:, None],
                "task": task[:, None],
                **{key: getattr(signal, name)[:, None]
                   for name, key in (("flags", "record_flags"), ("marks", "mark_count"), ("errors", "record_errors"))
                   if getattr(signal, name) is not None},
                "hb_unit": signal.unit,
                "hb_quantity": signal.metadata["quantity"],
            },
        )
    if "txt" in formats:
        values = signal.data if native else np.stack([hbo, hbr, total], axis=-1)
        counts = signal.marks if signal.marks is not None else np.zeros(len(time))
        numeric = np.column_stack([time, task, np.zeros(len(time)), counts, values.reshape(len(time), -1)])
        np.savetxt(
            out / "nirs_data.txt",
            numeric,
            fmt="%.6f" if native else "%.17g",
            delimiter="\t",
            header=(
                f"quantity={signal.metadata['quantity']}; unit={signal.unit}; "
                "columns=time,task,mark,count,HbO/HbR/HbT per pair"
            ),
        )
    (out / "hb_metadata.json").write_text(
        json.dumps(
            {
                "unit": signal.unit,
                "quantity": signal.metadata["quantity"],
                "channels": signal.channels,
                "provenance": signal.metadata,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return paths
