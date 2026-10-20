"""Cedalion data contract: defines data formats and conversions between fnirs-flow and Cedalion."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fnirs_flow.adapters.cedalion_steps import _timeseries, read_snirf

logger = logging.getLogger(__name__)


class CedalionDataContract:
    """Data contract for Cedalion backend.

    Defines how data is converted between fnirs-flow's internal representation
    and Cedalion's data format.
    """

    # Cedalion uses xarray DataArrays with specific dimension names
    DIMENSIONS = {
        "time": "time",
        "channel": "channel",
        "wavelength": "wavelength",
        "chromophore": "chromo",
    }

    # Coordinate systems
    COORDINATE_SYSTEMS = {
        "head": "head",
        "mni": "mni",
        "native": "native",
    }

    # Supported data types
    DATA_TYPES = {
        "intensity": "RawIntensity",
        "optical_density": "OpticalDensity",
        "concentration": "HaemoglobinData",
    }

    @classmethod
    def validate_snirf_input(cls, source: str | Path) -> list[str]:
        """Check the path contract without loading Cedalion or the file contents."""
        if not isinstance(source, (str, Path)):
            return ["Cedalion SNIRF input must be a file path"]
        if not Path(source).is_file():
            return [f"SNIRF file does not exist: {source}"]
        return []

    @classmethod
    def create_recording_from_snirf(cls, source: str | Path, recording_index: int | None = None) -> Any:
        """Read one Recording from a SNIRF path using the upstream file API."""
        if not isinstance(source, (str, Path)):
            raise TypeError("Cedalion SNIRF input must be a file path")
        return read_snirf(str(source), recording_index=recording_index)

    @classmethod
    def recording_to_snirf(cls, recording: Any, path: str | Path) -> Path:
        """Write a Recording through Cedalion's write_snirf(path, recordings)."""
        try:
            import cedalion.io

            target = Path(path)
            if target.exists():
                raise FileExistsError(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            cedalion.io.write_snirf(target, recording)
            return target
        except ImportError:
            raise ImportError("Cedalion is required for SNIRF conversion") from None

    @classmethod
    def get_wavelengths(cls, recording: Any) -> list[float]:
        """Extract wavelengths from a Cedalion Recording."""
        try:
            if hasattr(recording, "timeseries"):
                return sorted(float(value) for value in recording.wavelengths)
            if hasattr(recording, "dims") and "wavelength" in recording.dims:
                return sorted(recording.wavelength.values.tolist())
            return []
        except (AttributeError, TypeError) as e:
            logger.debug("Could not extract wavelengths: %s", e)
            return []

    @classmethod
    def get_chromophores(cls, recording: Any) -> list[str]:
        """Extract chromophores from a Cedalion Recording."""
        try:
            timeseries = _timeseries(recording)
            if "chromo" in timeseries.dims:
                return sorted(timeseries.chromo.values.tolist())
            return []
        except (AttributeError, TypeError) as e:
            logger.debug("Could not extract chromophores: %s", e)
            return []

    @classmethod
    def get_channel_labels(cls, recording: Any) -> list[str]:
        """Extract channel labels from a Cedalion Recording."""
        try:
            timeseries = _timeseries(recording)
            if "channel" in timeseries.dims:
                result: list[str] = timeseries.channel.values.tolist()
                return result
            return []
        except (AttributeError, TypeError) as e:
            logger.debug("Could not extract channel labels: %s", e)
            return []

    @classmethod
    def get_sampling_frequency(cls, recording: Any) -> float:
        """Extract sampling frequency from a Cedalion Recording."""
        try:
            timeseries = _timeseries(recording)
            if hasattr(timeseries, "time"):
                # Calculate from time dimension
                times = timeseries.time.values
                if len(times) > 1:
                    from cedalion.sigproc.frequency import sampling_rate

                    return float(sampling_rate(timeseries).to("Hz").magnitude)
            return 0.0
        except (AttributeError, TypeError, ZeroDivisionError) as e:
            logger.debug("Could not extract sampling frequency: %s", e)
            return 0.0
