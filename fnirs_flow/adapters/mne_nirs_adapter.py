"""MNE-NIRS adapter: wraps MNE-NIRS functions for fnirs-flow execution.

Each adapter step emits a structured ArtifactRecord with artifact integrity,
software versions, parameters, and subject/session/run tracking.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.adapters.mne_nirs_analysis import (
    GLMInputDataError,
    block_averaging,
    build_design_matrix,
    channel_output,
    estimate_contrast,
    first_level_glm,
    roi_output,
)
from fnirs_flow.adapters.mne_nirs_io import capture_versions, read_raw_snirf, signal_artifact_type
from fnirs_flow.adapters.mne_nirs_preprocessing import (
    beer_lambert_law,
    cbsi_motion_correction,
    compute_coefficient_of_variation,
    compute_snr,
    filter_raw,
    ica_motion_correction,
    notch_filter,
    optical_density,
    pca_motion_correction,
    scalp_coupling_index,
    short_channel_regression,
    short_channels,
    snr_threshold_db,
    source_detector_distances,
    spline_motion_correction,
    temporal_derivative_distribution_repair,
    wavelet_motion_correction,
)
from fnirs_flow.data.bids_events import onset_sample_index
from fnirs_flow.domain.artifacts import ArtifactRecord, ArtifactStore, ProvenanceRecord
from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_METHODS
from fnirs_flow.infrastructure.preprocessing_cache import cached_signal


def _copy_raw_with_data(raw: Any, new_data: np.ndarray) -> Any:
    """Replace samples on a copy and preserve timing, bads and annotations."""
    result = raw.copy().load_data()
    if new_data.shape != result.get_data().shape:
        raise ValueError("A signal transformation must preserve channel and sample identity.")
    result._data[...] = new_data
    return result


def _compute_raw_hash(raw: Any) -> str:
    """Compute a content hash of an MNE Raw object."""
    try:
        data = np.ascontiguousarray(raw.get_data(), dtype="<f8")
        identity = (list(raw.ch_names), data.shape, float(raw.info["sfreq"]),
                    int(getattr(raw, "first_samp", 0)), list(raw.get_channel_types()))
        digest = hashlib.sha256(repr(identity).encode("utf-8"))
        digest.update(data.data)
        return digest.hexdigest()
    except (AttributeError, KeyError, ValueError, TypeError):
        # An unavailable signal must not look like a verified content digest.
        return ""


def _check_channel_metrics(raw: Any, *values: Any) -> None:
    if any(np.shape(metric) != (len(raw.ch_names),) for metric in values):
        raise ValueError("Expected one QC value per measurement channel.")


class MneNirsAdapter:
    """Adapter for MNE-NIRS backend execution.

    Each step:
      1. Executes the MNE-NIRS function
      2. Records provenance (parameters and versions)
      3. Emits a structured ArtifactRecord
      4. Writes real artifact files (JSON/TSV) to outdir
    """

    backend_id = "mne_nirs"

    def __init__(
        self,
        subject: str = "",
        session: str = "",
        task: str = "",
        run: str = "",
        outdir: str | Path | None = None,
    ) -> None:
        self._versions = capture_versions()
        self._provenance = ProvenanceRecord()
        self._artifacts = ArtifactStore()
        self._subject = subject
        self._session = session
        self._task = task
        self._run = run
        self._outdir = Path(outdir) if outdir else None
        self._artifact_sequence = 0
        if self._outdir:
            self._outdir.mkdir(parents=True, exist_ok=True)

    def _entity_prefix(self) -> str:
        """Return a collision-safe BIDS-like prefix for generated artifacts."""
        prefix = f"sub-{self._subject}" if self._subject else "sub-unknown"
        if self._session:
            prefix += f"_ses-{self._session}"
        if self._task:
            prefix += f"_task-{self._task}"
        if self._run:
            prefix += f"_run-{self._run}"
        return prefix

    def _entity_id(self) -> str:
        return "_".join(value for value in (self._subject, self._session, self._task, self._run) if value)

    @property
    def versions(self) -> dict[str, str]:
        return self._versions

    @property
    def provenance(self) -> ProvenanceRecord:
        return self._provenance

    @property
    def artifacts(self) -> ArtifactStore:
        return self._artifacts

    def _emit_artifact(
        self,
        artifact_type: str,
        raw: Any,
        step_id: str,
        parameters: dict[str, Any],
    ) -> ArtifactRecord:
        """Emit a structured artifact record for a step."""
        checksum = _compute_raw_hash(raw) if raw is not None else ""
        self._artifact_sequence += 1
        artifact_id = f"{step_id}-{self._entity_id()}-{self._artifact_sequence}"
        record = ArtifactRecord(
            artifact_id=artifact_id,
            subject=self._subject,
            session=self._session,
            task=self._task,
            run=self._run,
            step_id=step_id,
            artifact_type=artifact_type,
            sha256=checksum,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._artifacts.register(record)
        return record

    def _write_artifact_file(
        self,
        step_id: str,
        suffix: str,
        data: dict[str, Any],
        fmt: str = "json",
        *,
        instance: str = "",
    ) -> Path | None:
        """Write an artifact file to outdir. Returns path if written."""
        if not self._outdir:
            return None
        prefix = self._entity_prefix()
        if instance:
            prefix += f"_node-{instance}"
        filename = f"{prefix}_desc-{suffix}.{fmt}"
        path = self._outdir / filename
        import json as _json

        path.write_text(_json.dumps(data, indent=2, default=str), encoding="utf-8")
        resolved_path = path.resolve()
        self._artifacts.register(
            ArtifactRecord(
                artifact_id=f"{step_id}-{suffix}-{self._entity_id()}" + (f"-{instance}" if instance else ""),
                subject=self._subject,
                session=self._session,
                task=self._task,
                run=self._run,
                step_id=step_id,
                artifact_type="".join(part.title() for part in suffix.split("_")),
                path=str(resolved_path),
                sha256=hashlib.sha256(resolved_path.read_bytes()).hexdigest(),
                created_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        return path

    def _write_qc_report(self, step_id: str, qc: dict[str, Any]) -> None:
        """Store an immutable JSON report and its channel-level TSV for this step."""
        if not self._outdir:
            self._emit_artifact("QCReport", None, step_id, {})
            return
        import csv
        import json

        self._artifact_sequence += 1
        identity = f"{step_id}-{self._artifact_sequence}"
        prefix = f"{self._entity_prefix()}_desc-{identity}"
        report_path = self._outdir / f"{prefix}_qc_summary.json"
        channels_path = self._outdir / f"{prefix}_qc_channels.tsv"
        report_path.write_text(json.dumps(qc, indent=2, allow_nan=False), encoding="utf-8")
        bad_mask = qc.get("bad_channel_mask", [])
        sci_vals = qc.get("sci_values", [])
        with channels_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, delimiter="\t")
            writer.writerow(["channel_idx", "sci", "is_bad"])
            for i in range(qc.get("n_channels", 0)):
                sci = sci_vals[i] if i < len(sci_vals) else ""
                is_bad = bad_mask[i] if i < len(bad_mask) else ""
                writer.writerow([i, sci, is_bad])
        for path, artifact_type in ((report_path, "QCReport"), (channels_path, "QCChannels")):
            self._artifacts.register(
                ArtifactRecord(
                    artifact_id=f"{identity}-{artifact_type}-{self._entity_id()}",
                    subject=self._subject,
                    session=self._session,
                    task=self._task,
                    run=self._run,
                    step_id=step_id,
                    artifact_type=artifact_type,
                    path=str(path.resolve()),
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    created_at=datetime.now(timezone.utc).isoformat(),
                )
            )

    def read_run(self, filepath: str | Path) -> Any:
        """Read a supported intensity or processed recording."""
        raw = cached_signal(self._versions, lambda: read_raw_snirf(filepath))
        source_name = Path(filepath).name
        self._provenance.log(
            step_id="read_run",
            parameters={"source_file": source_name},
        )
        self._emit_artifact(signal_artifact_type(raw), raw, "read_run", {"source_file": source_name})
        # Write import summary
        summary = {
            "step": "read_run",
            "source_file": source_name,
            "n_channels": len(raw.ch_names),
            "n_times": len(raw.times),
            "sfreq": raw.info.get("sfreq", 0),
            "ch_names": raw.ch_names[:20],
            "duration_s": float(raw.times[-1]) if len(raw.times) > 0 else 0,
        }
        if hasattr(raw, "_fnirs_flow_native"):
            summary["native"] = raw._fnirs_flow_native
        self._write_artifact_file("read_run", "import_summary", summary)
        return raw

    def to_optical_density(self, raw: Any) -> Any:
        """Convert intensity to optical density."""
        result = cached_signal(self._versions, lambda: optical_density(raw))
        self._provenance.log(
            step_id="optical_density",
            parameters={},
        )
        self._emit_artifact("OpticalDensity", result, "optical_density", {})
        # Write OD summary
        data = result.get_data()
        summary = {
            "step": "optical_density",
            "n_channels": data.shape[0],
            "n_times": data.shape[1],
            "od_mean": float(np.mean(data)) if data.size > 0 else 0,
            "od_std": float(np.std(data)) if data.size > 0 else 0,
        }
        self._write_artifact_file("optical_density", "od_summary", summary)
        return result

    def compute_qc(
        self,
        raw: Any,
        sci_threshold: float = 0.8,
        sd_distance_min: float = 0.01,
        sd_distance_max: float = 0.08,
        min_sci_pass_rate: float | None = None,
        preset: str | None = None,
    ) -> dict[str, Any]:
        """Compute QC metrics."""
        if not np.isfinite(sci_threshold) or not 0 <= sci_threshold <= 1:
            raise ValueError("sci_threshold must be between 0 and 1")
        if not 0 <= sd_distance_min <= sd_distance_max < np.inf:
            raise ValueError("sd_distance_min must not exceed sd_distance_max")
        if min_sci_pass_rate is not None and not 0 <= min_sci_pass_rate <= 1:
            raise ValueError("min_sci_pass_rate must be between 0 and 1")
        sci_values = np.asarray(scalp_coupling_index(raw), dtype=float)
        sd_dists = np.asarray(source_detector_distances(raw.info), dtype=float)
        short_chs = short_channels(raw.info)
        _check_channel_metrics(raw, sci_values, sd_dists, short_chs)
        finite_sci = sci_values[np.isfinite(sci_values)]
        finite_distances = sd_dists[np.isfinite(sd_dists)]
        bad_channel_mask = ~np.isfinite(sci_values) | (sci_values < sci_threshold)

        qc = {
            "sci_mean": float(finite_sci.mean()) if finite_sci.size else 0.0,
            "sci_min": float(finite_sci.min()) if finite_sci.size else 0.0,
            "sci_pass_rate": float((np.isfinite(sci_values) & (sci_values >= sci_threshold)).mean())
            if sci_values.size
            else 0.0,
            "n_channels": len(sci_values),
            "channel_names": list(getattr(raw, "ch_names", [])),
            "n_bad_channels": int(bad_channel_mask.sum()),
            "n_invalid_sci": int((~np.isfinite(sci_values)).sum()),
            "n_short_channels": int(short_chs.sum()) if hasattr(short_chs, "sum") else 0,
            "sd_distance_mean": float(finite_distances.mean()) if finite_distances.size else 0.0,
            "sd_distance_pass_rate": float(
                ((sd_dists >= sd_distance_min) & (sd_dists <= sd_distance_max) & np.isfinite(sd_dists)).mean()
            )
            if sd_dists.size
            else 0.0,
            "sci_values": [float(value) if np.isfinite(value) else None for value in sci_values],
            "bad_channel_mask": bad_channel_mask.tolist(),
            "sci_threshold": sci_threshold,
            "sd_distance_min": sd_distance_min,
            "sd_distance_max": sd_distance_max,
            "min_sci_pass_rate": min_sci_pass_rate,
            "preset": preset,
        }
        if min_sci_pass_rate is not None:
            qc["sci_gate_passed"] = qc["sci_pass_rate"] >= min_sci_pass_rate

        self._provenance.log(
            step_id="compute_qc",
            parameters={
                "sci_threshold": sci_threshold,
                "sd_distance_min": sd_distance_min,
                "sd_distance_max": sd_distance_max,
                "min_sci_pass_rate": min_sci_pass_rate,
                "preset": preset,
            },
        )
        self._write_qc_report("compute_qc", qc)
        return qc

    def apply_motion_correction(
        self,
        raw: Any,
        method: str = "tddr",
        **kwargs: Any,
    ) -> Any:
        """Apply motion correction."""
        data = raw.get_data()
        if not np.isfinite(data).all():
            raise ValueError("Motion correction requires finite signal data.")

        resolved: dict[str, Any] = {"method": method}
        if method == "tddr":
            if hasattr(raw, "annotations") and any(
                str(label).lower().startswith(("bad boundary", "edge boundary"))
                for label in raw.annotations.description
            ):
                raise ValueError("Run TDDR on each continuous segment before concatenation.")
            result = cached_signal(self._versions, lambda: temporal_derivative_distribution_repair(raw))
        elif method == "wavelet":
            resolved.update(
                wavelet_level=kwargs.get("wavelet_level", 5),
                threshold_type=kwargs.get("threshold_type", "soft"),
            )
            corrected = cached_signal(
                self._versions, lambda: wavelet_motion_correction(
                    data,
                    wavelet_level=resolved["wavelet_level"],
                    threshold_type=resolved["threshold_type"],
                ),
            )
            result = _copy_raw_with_data(raw, corrected)
        elif method == "spline":
            resolved.update(
                spline_segments=kwargs.get("spline_segments", 3),
                threshold=kwargs.get("threshold", 1.0),
            )
            corrected = cached_signal(
                self._versions, lambda: spline_motion_correction(
                    data,
                    spline_segments=resolved["spline_segments"],
                    threshold=resolved["threshold"],
                    artifact_mask=kwargs.get("artifact_mask"),
                ),
            )
            result = _copy_raw_with_data(raw, corrected)
        elif method == "ica":
            resolved.update(
                n_components=kwargs.get("n_components"),
                threshold=kwargs.get("threshold", 3.0),
            )
            corrected, components = cached_signal(
                self._versions, lambda: ica_motion_correction(
                    data,
                    n_components=resolved["n_components"],
                    threshold=resolved["threshold"],
                ),
            )
            result = _copy_raw_with_data(raw, corrected)
        elif method == "pca":
            resolved.update(
                n_components=kwargs.get("n_components", 0.95),
                threshold=kwargs.get("threshold", 3.0),
            )
            corrected = cached_signal(
                self._versions, lambda: pca_motion_correction(
                    data,
                    n_components=resolved["n_components"],
                    threshold=resolved["threshold"],
                ),
            )
            result = _copy_raw_with_data(raw, corrected)
        elif method == "cbsi":
            raise ValueError("CBSI requires separate HbO/HbR signals. Use apply_cbsi_correction() instead.")
        else:
            raise ValueError(
                f"Unknown motion correction method: {method}. Supported: tddr, wavelet, spline, ica, pca, cbsi"
            )

        self._provenance.log(
            step_id="motion_correction",
            parameters=resolved,
        )
        self._emit_artifact(
            signal_artifact_type(raw),
            result,
            "motion_correction",
            resolved,
        )
        # Write motion correction report
        report = {
            "step": "motion_correction",
            "method": method,
            "parameters": resolved,
        }
        self._write_artifact_file("motion_correction", "motion_report", report)
        if method == "ica" and kwargs.get("return_components"):
            return {"od_corrected": result, "ica_components": components}
        return result

    def apply_cbsi_correction(self, hbo: Any, hbr: Any) -> tuple[Any, Any]:
        """Apply CBSI motion correction to HbO and HbR signals."""
        pairs = [name.rsplit(" ", 1)[0] for name in hbo.ch_names]
        if (
            set(hbo.get_channel_types()) != {"hbo"}
            or set(hbr.get_channel_types()) != {"hbr"}
            or len(set(pairs)) != len(pairs)
            or pairs != [name.rsplit(" ", 1)[0] for name in hbr.ch_names]
            or hbo.first_samp != hbr.first_samp
            or hbo.info["sfreq"] != hbr.info["sfreq"]
            or hbo.info["meas_date"] != hbr.info["meas_date"]
        ):
            raise ValueError("CBSI requires matching HbO/HbR optodes and sample clocks.")
        hbo_data = hbo.get_data()
        hbr_data = hbr.get_data()
        if any(np.any(np.all(x == x[:, :1], axis=1)) for x in (hbo_data, hbr_data)):
            raise ValueError("CBSI is undefined for a resting chromophore with zero variance.")
        corrected_hbo, corrected_hbr = cbsi_motion_correction(hbo_data, hbr_data)

        hbo = _copy_raw_with_data(hbo, corrected_hbo)
        hbr = _copy_raw_with_data(hbr, corrected_hbr)

        self._provenance.log(
            step_id="cbsi_correction",
            parameters={},
        )
        self._emit_artifact("HaemoglobinData", hbo, "cbsi_correction", {})
        return hbo, hbr

    def apply_filter(
        self,
        raw: Any,
        l_freq: float = 0.01,
        h_freq: float = 0.2,
        filter_type: str = "bandpass",
        implementation: str = "fir",
        **kwargs: Any,
    ) -> Any:
        """Apply filter to raw data."""
        resolved = {
            "filter_type": filter_type,
            "implementation": implementation,
            "l_freq": l_freq if filter_type == "bandpass" else None,
            "h_freq": h_freq if filter_type in {"bandpass", "lowpass"} else None,
            **kwargs,
        }
        if implementation == "fir":
            resolved.setdefault("fir_design", "firwin")
            resolved.setdefault("phase", "zero")
            resolved.setdefault("fir_window", "hamming")
            resolved.setdefault("pad", "reflect_limited")
        elif implementation == "scipy_butterworth_sos":
            resolved.setdefault("design", "butterworth")
            resolved.setdefault("order", 4)
            resolved.setdefault("representation", "sos")
            resolved.setdefault("phase", "zero_sosfiltfilt")

        if filter_type == "bandpass":
            result = cached_signal(
                self._versions, lambda: filter_raw(raw, l_freq=l_freq, h_freq=h_freq, method=implementation, **kwargs)
            )
        elif filter_type == "notch":
            freqs = kwargs.get("freqs", [50.0, 100.0])
            notch_kwargs = {key: value for key, value in kwargs.items() if key != "freqs"}
            result = cached_signal(
                self._versions, lambda: notch_filter(raw, freqs=freqs, method=implementation, **notch_kwargs)
            )
        elif filter_type == "lowpass":
            result = cached_signal(
                self._versions, lambda: filter_raw(raw, l_freq=None, h_freq=h_freq, method=implementation, **kwargs)
            )
        else:
            raise ValueError(f"Unknown filter type: {filter_type}. Supported: bandpass, notch, lowpass")

        if implementation == "fir":
            sfreq = float(raw.info["sfreq"])
            try:
                from mne.filter import create_filter

                filter_length = len(
                    create_filter(
                        None,
                        sfreq,
                        l_freq if filter_type == "bandpass" else None,
                        h_freq if filter_type in {"bandpass", "lowpass"} else None,
                        method="fir",
                        fir_design=resolved.get("fir_design", "firwin"),
                        phase=resolved.get("phase", "zero"),
                        verbose=False,
                    )
                )
            except (ImportError, TypeError, ValueError):
                filter_length = None
            resolved["filter_length_samples"] = filter_length
            resolved["filter_length_seconds"] = filter_length / sfreq if filter_length else None

        self._provenance.log(
            step_id="filtering",
            parameters=resolved,
        )
        self._emit_artifact("OpticalDensity", result, "filtering", resolved)
        # Write filter summary
        summary = {
            "step": "filtering",
            **resolved,
        }
        self._write_artifact_file("filtering", "filter_summary", summary)
        return result

    def compute_advanced_qc(
        self,
        raw: Any,
        sci_threshold: float = 0.8,
        cv_threshold: float = 0.15,
        snr_threshold: float = 2.0,
        *,
        od: Any | None = None,
    ) -> dict[str, Any]:
        """Assess intensity CV, with SCI and spectral SNR evaluated after OD conversion."""
        if set(raw.get_channel_types()) != {"fnirs_cw_amplitude"}:
            raise ValueError("Combined QC requires raw continuous-wave intensity for the CV calculation.")
        data = raw.get_data()

        for name, value, lower, upper in (
            ("sci_threshold", sci_threshold, 0.0, 1.0),
            ("cv_threshold", cv_threshold, 0.0, None),
            ("snr_threshold", snr_threshold, 0.0, None),
        ):
            if not np.isfinite(value) or value < lower or (upper is not None and value > upper):
                range_text = f"{lower} and {upper}" if upper is not None else f"at least {lower}"
                raise ValueError(f"{name} must be between {range_text}")

        if od is None:
            od = optical_density(raw)
        elif (od.ch_names != raw.ch_names or set(od.get_channel_types()) != {"fnirs_od"}
              or od.info["sfreq"] != raw.info["sfreq"] or od.first_samp != raw.first_samp
              or od.n_times != raw.n_times):
            raise ValueError("Combined QC requires aligned optical density channels and sampling times.")
        od_data = od.get_data()
        sci_values = np.asarray(scalp_coupling_index(od), dtype=float)
        cv_values = compute_coefficient_of_variation(data)
        invalid_intensity = ~np.isfinite(data).all(axis=1) | np.any(data <= 0, axis=1)
        cv_values[invalid_intensity] = np.inf
        snr_values = compute_snr(od_data, fs=raw.info["sfreq"])
        sd_dists = np.asarray(source_detector_distances(raw.info), dtype=float)
        short_chs = short_channels(raw.info)
        _check_channel_metrics(raw, sci_values, sd_dists, short_chs, cv_values, snr_values)

        bad_mask = (
            ~np.isfinite(cv_values) | (cv_values > cv_threshold)
            | ~np.isfinite(snr_values) | (snr_values < snr_threshold_db(snr_threshold))
            | ~np.isfinite(sci_values) | (sci_values < sci_threshold)
            | np.isin(raw.ch_names, raw.info.get("bads", []))
        )
        optode_pairs = np.asarray([name.rsplit(" ", 1)[0] for name in raw.ch_names])
        bad_mask = np.isin(optode_pairs, optode_pairs[bad_mask])

        finite_sci = sci_values[np.isfinite(sci_values)]
        finite_cv = cv_values[np.isfinite(cv_values)]
        finite_snr = snr_values[np.isfinite(snr_values)]
        finite_distances = sd_dists[np.isfinite(sd_dists)]
        qc = {
            "sci_mean": float(np.mean(finite_sci)) if finite_sci.size else 0.0,
            "sci_min": float(np.min(finite_sci)) if finite_sci.size else 0.0,
            "sci_pass_rate": float((np.isfinite(sci_values) & (sci_values >= sci_threshold)).mean())
            if sci_values.size
            else 0.0,
            "cv_mean": float(np.mean(finite_cv)) if finite_cv.size else 0.0,
            "cv_max": float(np.max(finite_cv)) if finite_cv.size else 0.0,
            "snr_unit": "dB",
            "snr_threshold_unit": "power ratio",
            "snr_mean": float(np.mean(finite_snr)) if finite_snr.size else 0.0,
            "snr_min": float(np.min(finite_snr)) if finite_snr.size else 0.0,
            "n_channels": len(sci_values),
            "channel_names": list(getattr(raw, "ch_names", [])),
            "n_short_channels": int(short_chs.sum()) if hasattr(short_chs, "sum") else 0,
            "sd_distance_mean": float(np.mean(finite_distances)) if finite_distances.size else 0.0,
            "n_bad_channels": int(bad_mask.sum()),
            "bad_channel_percentage": float(100 * bad_mask.mean()),
            "bad_channel_mask": bad_mask.tolist(),
            "sci_values": [float(value) if np.isfinite(value) else None for value in sci_values],
            "n_invalid_sci": int((~np.isfinite(sci_values)).sum()),
            "signal_receipts": {
                "intensity_float64_le_sha256": hashlib.sha256(np.ascontiguousarray(data, dtype="<f8").data).hexdigest(),
                "od_float64_le_sha256": hashlib.sha256(np.ascontiguousarray(od_data, dtype="<f8").data).hexdigest(),
                "sfreq_hz": float(raw.info["sfreq"]),
                "channel_names": list(raw.ch_names),
                "sci_band_hz": [0.7, 1.5],
            },
            "thresholds": {
                "sci": sci_threshold,
                "cv": cv_threshold,
                "snr": snr_threshold,
            },
        }

        self._provenance.log(
            step_id="compute_advanced_qc",
            parameters={
                "sci_threshold": sci_threshold,
                "cv_threshold": cv_threshold,
                "snr_threshold": snr_threshold,
            },
        )
        self._write_qc_report("compute_advanced_qc", qc)
        return qc

    def compute_sci_qc(
        self,
        raw: Any,
        l_freq: float = 0.7,
        h_freq: float = 1.5,
        threshold: float = 0.8,
    ) -> dict[str, Any]:
        """Compute only the declared scalp-coupling-index assessment."""
        sfreq = float(raw.info["sfreq"])
        if not 0 < l_freq < h_freq < sfreq / 2 or not 0 <= threshold <= 1:
            raise ValueError("SCI requires an ordered cardiac band below Nyquist and a threshold in [0, 1].")
        if raw.info.get("lowpass", sfreq / 2) < h_freq or raw.info.get("highpass", 0) > l_freq:
            raise ValueError("The recording's prior filter cuts into the SCI cardiac band.")
        values = np.asarray(scalp_coupling_index(raw, l_freq=l_freq, h_freq=h_freq), dtype=float)
        _check_channel_metrics(raw, values)
        passed = np.isfinite(values) & (values >= threshold)
        parameters = {"l_freq": l_freq, "h_freq": h_freq, "threshold": threshold}
        result = {
            "channel_names": list(raw.ch_names),
            "sci_values": [float(value) if np.isfinite(value) else None for value in values],
            "pass_mask": passed.tolist(),
            "pass_rate": float(passed.mean()) if passed.size else 0.0,
            **parameters,
        }
        self._provenance.log(step_id="sci_check", parameters=parameters)
        self._emit_artifact("QCReport", raw, "sci_check", parameters)
        return result

    def compute_cv_qc(
        self,
        raw: Any,
        cv_threshold: float = 0.15,
    ) -> dict[str, Any]:
        """Compute CV on untransformed linear fNIRS intensities."""
        if set(raw.get_channel_types()) != {"fnirs_cw_amplitude"}:
            raise ValueError("CV requires raw continuous-wave intensity, before optical-density conversion.")
        if not np.isfinite(cv_threshold) or cv_threshold < 0:
            raise ValueError("CV threshold must be finite and nonnegative.")
        data = raw.get_data()
        values = np.asarray(compute_coefficient_of_variation(data), dtype=float)
        values[np.any(data <= 0, axis=1)] = np.inf
        passed = np.isfinite(values) & (values <= cv_threshold)
        parameters = {"cv_threshold": cv_threshold}
        result = {
            "cv_values": [float(value) if np.isfinite(value) else None for value in values],
            "pass_mask": passed.tolist(),
            "pass_rate": float(passed.mean()) if passed.size else 0.0,
            **parameters,
        }
        self._provenance.log(step_id="cv_check", parameters=parameters)
        self._emit_artifact("QCReport", raw, "cv_check", parameters)
        return result

    def compute_snr_qc(
        self,
        raw: Any,
        snr_threshold: float = 2.0,
        method: str = "spectral_power_ratio",
    ) -> dict[str, Any]:
        """Compute only the implemented spectral-power-ratio SNR assessment."""
        if method != "spectral_power_ratio":
            raise ValueError("snr_check currently supports only method='spectral_power_ratio'")
        values = np.asarray(compute_snr(raw.get_data(), fs=raw.info["sfreq"]), dtype=float)
        passed = np.isfinite(values) & (values >= snr_threshold_db(snr_threshold))
        parameters = {"snr_threshold": snr_threshold, "method": method}
        result = {
            "snr_unit": "dB",
            "snr_threshold_unit": "power ratio",
            "snr_values": [float(value) if np.isfinite(value) else None for value in values],
            "pass_mask": passed.tolist(),
            "pass_rate": float(passed.mean()) if passed.size else 0.0,
            **parameters,
        }
        self._provenance.log(step_id="snr_check", parameters=parameters)
        self._emit_artifact("QCReport", raw, "snr_check", parameters)
        return result

    def block_averaging(
        self,
        raw: Any,
        baseline_window: list[float] | tuple[float, float] = (-5.0, 0.0),
        response_window: list[float] | tuple[float, float] = (0.0, 20.0),
        baseline_correction: str = "mean",
        events: Any | None = None,
    ) -> dict[str, Any]:
        """Compute block averages while preserving all declared parameters."""
        if events is None:
            raise ValueError("block_averaging requires 'events'")
        if baseline_correction not in {"mean", "zscore"}:
            raise ValueError("baseline_correction must be 'mean' or 'zscore'")
        parameters = {
            "baseline_window": list(baseline_window),
            "response_window": list(response_window),
            "baseline_correction": baseline_correction,
        }
        if len(baseline_window) != 2 or len(response_window) != 2:
            raise ValueError("baseline_window and response_window must contain exactly two values")
        baseline_bounds = (float(baseline_window[0]), float(baseline_window[1]))
        response_bounds = (float(response_window[0]), float(response_window[1]))
        sfreq = float(raw.info["sfreq"])
        if isinstance(events, list) and events and isinstance(events[0], dict):
            samples = np.array([[row["onset"], row["duration"]] for row in events], dtype=float)
            if not np.isfinite(samples).all() or (samples[:, 1] < 0).any():
                raise ValueError("Event rows require finite onsets and nonnegative durations.")
            events = [
                [onset_sample_index(onset, sfreq), max(1, round(duration * sfreq)), 1] for onset, duration in samples
            ]
        result = block_averaging(
            raw.get_data(),
            np.asarray(events),
            sfreq=sfreq,
            baseline_window=baseline_bounds,
            response_window=response_bounds,
            baseline_correction=baseline_correction,
        )
        self._provenance.log(step_id="block_averaging", parameters=parameters)
        self._emit_artifact("AverageResponse", None, "block_averaging", parameters)
        return result

    def apply_short_channel_regression(
        self,
        raw: Any,
        short_channel_threshold: float = 0.01,
        method: str = "linear",
        require_short_channels: bool = False,
    ) -> Any:
        """Apply short-channel regression to remove systemic physiological noise."""
        if method not in SHORT_CHANNEL_METHODS:
            raise ValueError(f"Unsupported short-channel regression method {method!r}.")
        data = raw.get_data()
        short_ch_mask = short_channels(raw.info, threshold=short_channel_threshold)

        finite = np.isfinite(data).all(axis=1)
        usable_channels = ~np.isin(raw.ch_names, raw.info.get("bads", []))
        finite &= usable_channels
        usable = data[short_ch_mask & finite]
        n_usable = int(np.count_nonzero(np.any(usable != usable[:, :1], axis=1)))
        n_targets = int(np.count_nonzero(~short_ch_mask & finite))
        applied = bool(n_usable and n_targets)
        if require_short_channels and not applied:
            reason = ("No short channels remain." if not short_ch_mask.any() else
                      "No usable short-channel signal remains." if not n_usable else "No target channels remain.")
            raise ValueError(f"Short-channel regression was not applied. {reason}")
        self._provenance.log(
            step_id="short_channel_regression",
            parameters={"method": method, "short_channel_threshold": short_channel_threshold,
                        "n_short_channels": int(short_ch_mask.sum()), "n_usable_short": n_usable,
                        "n_targets": n_targets, "applied": applied},
        )
        if not applied:
            return raw
        cleaned_data = data.copy()
        cleaned_data[usable_channels] = short_channel_regression(
            data[usable_channels], short_ch_mask[usable_channels], method=method
        )
        raw = _copy_raw_with_data(raw, cleaned_data)
        raw._fnirs_flow_short_channel_regression = True
        self._emit_artifact("HaemoglobinData", raw, "short_channel_regression", {"method": method})
        return raw

    def apply_block_averaging(
        self,
        raw: Any,
        events: np.ndarray,
        baseline_window: tuple[float, float] = (-5.0, 0.0),
        response_window: tuple[float, float] = (0.0, 20.0),
        baseline_correction: str = "mean",
    ) -> dict[str, Any]:
        """Apply block/trial averaging."""
        data = raw.get_data()
        sfreq = raw.info["sfreq"]

        result = block_averaging(
            data,
            events,
            sfreq=sfreq,
            baseline_window=baseline_window,
            response_window=response_window,
            baseline_correction=baseline_correction,
        )

        self._provenance.log(
            step_id="block_averaging",
            parameters={
                "baseline_window": list(baseline_window),
                "response_window": list(response_window),
                "baseline_correction": baseline_correction,
                "n_trials": result["n_trials"],
            },
        )
        artifact_id = f"block-avg-{self._entity_id()}"
        self._artifacts.register(
            ArtifactRecord(
                artifact_id=artifact_id,
                subject=self._subject,
                session=self._session,
                task=self._task,
                run=self._run,
                step_id="block_averaging",
                artifact_type="ChannelSummary",
                created_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        return result

    def to_haemoglobin(self, raw: Any, ppf: Any = 6.0, sd_distances: Any = None) -> Any:
        """Convert OD to haemoglobin concentration."""
        result = cached_signal(self._versions, lambda: beer_lambert_law(raw, ppf=ppf, sd_distances=sd_distances))
        self._provenance.log(
            step_id="beer_lambert_law",
            parameters={"ppf": ppf},
        )
        self._emit_artifact("HaemoglobinData", result, "beer_lambert_law", {"ppf": ppf})
        # Write HB summary
        data = result.get_data()
        ch_names = result.ch_names if hasattr(result, "ch_names") else []
        summary = {
            "step": "beer_lambert_law",
            "ppf": ppf,
            "n_channels": data.shape[0],
            "n_times": data.shape[1],
            "ch_names": ch_names[:20],
            "hbo_mean": float(np.mean(data[::2])) if data.size > 0 else 0,
            "hbr_mean": float(np.mean(data[1::2])) if data.size > 1 else 0,
        }
        self._write_artifact_file("beer_lambert_law", "hb_summary", summary)
        return result

    def export_channel_results(self, results: dict[str, Any], outdir: Path) -> Path:
        """Export channel-level results to CSV."""
        import csv

        outdir.mkdir(parents=True, exist_ok=True)
        path = outdir / f"{self._entity_prefix()}_desc-channel_results.csv"

        # Handle both formats: channel_output dict or raw dict
        if "channels" in results:
            channel_list = results["channels"]
            keys = list(dict.fromkeys(k for ch in channel_list for k in ch if k != "channel_idx"))
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["channel_idx"] + keys)
                for ch in channel_list:
                    writer.writerow([ch.get("channel_idx", "")] + [ch.get(k, "") for k in keys])
        else:
            with open(path, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["channel", "hbo_beta", "hbr_beta", "hbo_t", "hbr_t", "p_value"])
                for ch_name, vals in results.items():
                    if isinstance(vals, dict):
                        writer.writerow(
                            [
                                ch_name,
                                vals.get("hbo_beta", ""),
                                vals.get("hbr_beta", ""),
                                vals.get("hbo_t", ""),
                                vals.get("hbr_t", ""),
                                vals.get("p_value", ""),
                            ]
                        )

        self._artifacts.register(
            ArtifactRecord(
                artifact_id=f"channel-results-{path.stem}",
                artifact_type="ChannelSummary",
                path=str(path),
                step_id="export_channel_results",
                subject=self._subject,
                session=self._session,
                task=self._task,
                run=self._run,
            )
        )
        return path

    def hb_stimulus_inference(
        self, raw: Any, *, atom_id: str | None = None, **parameters: Any,
    ) -> dict[str, Any]:
        from fnirs_flow.adapters.hb_stimulus import infer_recording

        if set(raw.get_channel_types()) != {"hbo", "hbr"}:
            raise ValueError("Connect paired haemoglobin to Hb Stimulus Inference.")
        result = infer_recording(raw, **parameters)
        result["parameters"] = parameters
        self._provenance.log(step_id="hb_stimulus_inference", parameters=parameters)
        # A graph may compare several candidate models for one recording.
        # Never put user-provided node names directly into filesystem paths.
        if atom_id:
            instance = hashlib.sha256(atom_id.encode()).hexdigest()[:20]
        else:
            self._artifact_sequence += 1
            instance = str(self._artifact_sequence)
        self._write_artifact_file("hb_stimulus_inference", "hb_stimulus_candidates", result, instance=instance)
        return result

    def cardiac_coupling_report(self, raw: Any, **parameters: Any) -> dict[str, Any]:
        from fnirs_flow.adapters.mne_nirs_quality import cardiac_coupling_report

        report = cardiac_coupling_report(raw, **parameters)
        self._provenance.log(step_id="cardiac_coupling_report", parameters=parameters)
        self._write_artifact_file("cardiac_coupling_report", "cardiac_coupling_report", report)
        return report

    def short_channel_pca_design(self, raw: Any, design: dict[str, Any], **parameters: Any) -> dict[str, Any]:
        from fnirs_flow.adapters.mne_nirs_nuisance import short_channel_pca_design

        result = short_channel_pca_design(raw, design, **parameters)
        summary = result["short_channel_pca"]
        self._provenance.log(step_id="short_channel_pca_design", parameters=summary)
        self._write_artifact_file("short_channel_pca_design", "short_channel_pca_design", summary)
        return result

    def build_design_matrix(
        self,
        raw: Any,
        events: np.ndarray,
        event_id: dict[str, int],
        hrf_model: str = "glover",
        drift_order: int = 1,
        high_pass: float = 0.01,
    ) -> dict[str, Any]:
        """Build a GLM design matrix from events."""
        sfreq = raw.info.get("sfreq", 10.0)
        result = build_design_matrix(
            raw,
            np.asarray(events),
            event_id,
            sfreq,
            hrf_model=hrf_model,
            drift_order=drift_order,
            high_pass=high_pass,
        )
        self._provenance.log(
            step_id="build_design_matrix",
            parameters={
                "hrf_model": hrf_model,
                "drift_order": drift_order,
                "high_pass": high_pass,
                "n_conditions": result.get("n_conditions", 0),
            },
        )
        self._emit_artifact(
            "DesignMatrix",
            raw,
            "build_design_matrix",
            {
                "hrf_model": hrf_model,
            },
        )
        # Write design matrix summary
        summary = {
            "step": "build_design_matrix",
            "n_samples": result.get("n_samples", 0),
            "n_conditions": result.get("n_conditions", 0),
            "conditions": result.get("conditions", []),
            "hrf_model": hrf_model,
        }
        self._write_artifact_file("build_design_matrix", "design_matrix_summary", summary)
        return result

    def fit_first_level_glm(
        self,
        raw: Any,
        design_matrix: dict[str, Any],
        hrf_model: str = "glover",
        noise_model: str = "ols",
        nonfinite_policy: str = "error",
    ) -> dict[str, Any]:
        """Fit first-level GLM."""
        try:
            result = first_level_glm(
                raw,
                design_matrix,
                hrf_model=hrf_model,
                noise_model=noise_model,
                nonfinite_policy=nonfinite_policy,
            )
        except GLMInputDataError as exc:
            self._write_artifact_file(
                "first_level_glm",
                "glm_input_quality_summary",
                {"step": "first_level_glm", **exc.details},
            )
            raise
        model = {
            "hrf_model": result["hrf_model"],
            "requested_hrf_model": result["requested_hrf_model"],
            "noise_model": result["noise_model"],
        }
        self._provenance.log(
            step_id="first_level_glm",
            parameters={**model, "nonfinite_policy": nonfinite_policy},
        )
        self._emit_artifact("GLMResult", raw, "first_level_glm", model)
        # Write GLM summary
        summary = {
            "step": "first_level_glm",
            "n_channels": result.get("n_channels", 0),
            "channel_indices": result.get("channel_indices", []),
            "n_conditions": result.get("n_conditions", 0),
            "conditions": result.get("conditions", []),
            "n_regressors": result.get("n_regressors", 0),
            "regressor_names": result.get("regressor_names", []),
            "df": result.get("df", 0),
            **model,
            **{key: result[key] for key in ("ar1_rho", "ar1_iterations", "covariance_method") if key in result},
            "data_quality_status": result.get("data_quality", {}).get("status", "passed"),
            "data_quality": result.get("data_quality", {}),
        }
        self._write_artifact_file("first_level_glm", "glm_summary", summary)
        return result

    def estimate_contrast(
        self,
        glm_result: dict[str, Any],
        contrasts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Estimate linear contrasts."""
        result = estimate_contrast(glm_result, contrasts)
        self._provenance.log(
            step_id="estimate_contrast",
            parameters={"n_contrasts": len(contrasts)},
        )
        self._emit_artifact(
            "ContrastResult",
            None,
            "estimate_contrast",
            {
                "n_contrasts": len(contrasts),
            },
        )
        return result

    def channel_output(self, contrast_result: dict[str, Any]) -> dict[str, Any]:
        """Export channel-level results."""
        result = channel_output(contrast_result)
        self._provenance.log(
            step_id="channel_output",
            parameters={"n_channels": result.get("n_channels", 0)},
        )
        artifact_id = f"channel-output-{self._entity_id()}"
        self._artifacts.register(
            ArtifactRecord(
                artifact_id=artifact_id,
                subject=self._subject,
                session=self._session,
                task=self._task,
                run=self._run,
                step_id="channel_output",
                artifact_type="ChannelSummary",
                created_at=datetime.now(timezone.utc).isoformat(),
            )
        )
        return result

    def roi_output(
        self,
        channel_results: dict[str, Any],
        atlas: str = "mni",
        roi_mapping: dict[str, list[int]] | None = None,
        aggregation: str = "mean",
    ) -> dict[str, Any]:
        """Export ROI-level results."""
        result = roi_output(
            channel_results,
            atlas=atlas,
            roi_mapping=roi_mapping,
            aggregation=aggregation,
        )
        self._provenance.log(
            step_id="roi_output",
            parameters={"atlas": atlas, "aggregation": aggregation, "n_rois": result.get("n_rois", 0)},
        )
        return result
