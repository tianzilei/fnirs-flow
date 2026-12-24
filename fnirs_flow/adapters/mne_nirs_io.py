"""MNE-NIRS I/O wrapper: read SNIRF/NIRx data via MNE-Python."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class MneSignalStageError(ValueError):
    """The recording is readable but incompatible with the requested signal stage."""


def _channel_types(raw: Any) -> set[str]:
    try:
        return set(raw.get_channel_types())
    except (AttributeError, TypeError, ValueError):
        return set()


def _artifact_type(channel_types: set[str]) -> str:
    if channel_types & {"hbo", "hbr"}:
        return "HaemoglobinData"
    if "fnirs_od" in channel_types:
        return "OpticalDensity"
    if channel_types & {"fnirs_cw_amplitude", "fnirs_fd_ac_amplitude", "fnirs_fd_phase"}:
        return "RawIntensity"
    return "SignalData"


def signal_artifact_type(raw: Any) -> str:
    """Describe the signal stage using the channel types returned by MNE."""
    return _artifact_type(_channel_types(raw))


def require_cw_intensity(raw: Any) -> None:
    channel_types = _channel_types(raw)
    actual = _artifact_type(channel_types)
    if actual != "RawIntensity" or "fnirs_cw_amplitude" not in channel_types:
        detected = ", ".join(sorted(channel_types)) or "unknown channels"
        raise MneSignalStageError(
            f"Optical-density conversion requires raw continuous-wave intensity. "
            f"Detected {actual} ({detected}). Select a raw recording or a flow configured for this signal stage."
        )


def read_raw_snirf(filepath: str | Path, **kwargs: Any) -> Any:
    """Read SNIRF or a local native recording via the shared MNE entry point.

    Args:
        filepath: Path to .snirf file
        **kwargs: Additional arguments passed to mne.io.read_raw_snirf

    Returns:
        MNE Raw object with fNIRS data
    """
    try:
        import mne

        path = Path(filepath)
        if path.suffix.lower() == ".hdr":
            return read_raw_nirx(path, normalized_markers=True, **kwargs)
        if path.suffix.lower() == ".nirs":
            from fnirs_flow.acquisition.matlab_nirs import read_matlab_nirs
            from fnirs_flow.acquisition.signals import to_mne
            from fnirs_flow.data.native import native_files

            native_files(path)
            signal, geometry = read_matlab_nirs(path, position_unit=kwargs.pop("position_unit", None))
            raw = to_mne(signal, geometry, track_acquisition=False)
            raw._fnirs_flow_native = signal.metadata
            return raw
        return mne.io.read_raw_snirf(str(filepath), **kwargs)
    except ImportError:
        raise ImportError(
            "MNE-Python is required for SNIRF reading. Install with: pip install fnirs-flow[mne]"
        ) from None


def read_raw_nirx(filepath: str | Path, *, normalized_markers: bool = False, **kwargs: Any) -> Any:
    """Read a NIRx file using MNE-Python.

    Args:
        filepath: Path to NIRx directory or file
        **kwargs: Additional arguments passed to mne.io.read_raw_nirx

    Returns:
        MNE Raw object with fNIRS data
    """
    try:
        import mne

        from fnirs_flow.acquisition.nirx_events import reconcile_nirx
        from fnirs_flow.data.native import native_files, nirx_stem

        source = Path(filepath)
        headers = [source] if source.is_file() else [p for p in source.glob("*.hdr") if not p.name.startswith(".")]
        if len(headers) == 1:
            native_files(headers[0])
        raw = mne.io.read_raw_nirx(str(filepath), **kwargs)
        if len(headers) != 1:
            return raw
        # Aurora trigger and condition files use the run name without "_config".
        companion_base = headers[0].with_name(nirx_stem(headers[0]) + ".hdr")
        return reconcile_nirx(raw, companion_base, normalized_markers=normalized_markers)
    except ImportError:
        raise ImportError(
            "MNE-Python is required for NIRx reading. Install with: pip install fnirs-flow[mne]"
        ) from None


def get_dataset_path(dataset_name: str = "fnirs_motor") -> Path:
    """Get the path to a built-in MNE dataset.

    Args:
        dataset_name: Name of the MNE dataset

    Returns:
        Path to the dataset directory
    """
    try:
        from mne.datasets import fnirs_motor

        return Path(fnirs_motor.data_path())
    except ImportError:
        raise ImportError(
            "MNE-Python is required for dataset access. Install with: pip install fnirs-flow[mne]"
        ) from None


def capture_versions() -> dict[str, str]:
    """Capture versions of MNE-related packages.

    Returns:
        Dict of package name -> version string
    """
    versions: dict[str, str] = {}

    try:
        import mne

        versions["mne"] = mne.__version__
    except ImportError:
        versions["mne"] = "not installed"

    try:
        import mne_nirs

        versions["mne-nirs"] = getattr(mne_nirs, "__version__", "unknown")
    except ImportError:
        versions["mne-nirs"] = "not installed"

    try:
        import mne_bids

        versions["mne-bids"] = getattr(mne_bids, "__version__", "unknown")
    except ImportError:
        versions["mne-bids"] = "not installed"

    import sys

    versions["python"] = sys.version.split()[0]

    return versions
