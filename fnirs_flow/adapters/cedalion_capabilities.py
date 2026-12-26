"""Cedalion capability detection and version checking."""

from __future__ import annotations

import importlib
import importlib.metadata
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


def detect_cedalion() -> dict[str, Any]:
    """Detect Cedalion installation and capabilities.

    Returns:
        Dictionary with:
        - installed: bool
        - version: str (if installed)
        - compatible: bool
        - supported_operations: list[str]
        - limitations: list[str]
    """
    limitations: list[str] = []
    supported_operations: list[str] = []
    result: dict[str, Any] = {
        "installed": False,
        "version": "",
        "compatible": False,
        "supported_operations": supported_operations,
        "limitations": limitations,
    }

    try:
        import cedalion
        result["installed"] = True
        version_str: str = str(getattr(cedalion, "__version__", "unknown"))
        result["version"] = version_str

        result["compatible"] = bool(re.fullmatch(r"26\.5\.1(?:\+[\w.]+)?", version_str))
        if not result["compatible"]:
            limitations.append(f"Validated Cedalion release is 26.5.1; found {version_str}")
        for distribution, expected in (("mne", "1.9."), ("numpy", "2.2.")):
            installed = importlib.metadata.version(distribution)
            if not installed.startswith(expected):
                result["compatible"] = False
                limitations.append(f"Cedalion 26.5.1 requires {distribution} {expected}x; found {installed}")

        # Check supported operations
        result["supported_operations"] = _detect_supported_operations(limitations)

    except ImportError as exc:
        result["compatible"] = False
        message = f"Cedalion dependency unavailable: {exc}" if result["installed"] else "Cedalion not installed"
        limitations.append(message)
    except Exception as e:
        result["compatible"] = False
        limitations.append(f"Error detecting Cedalion: {e}")

    return result


def _detect_supported_operations(limitations: list[str] | None = None) -> list[str]:
    """Check actual callables in the execution process, including optional imports."""
    targets = {
        "snirf_read": ("io", "read_snirf"),
        "int2od": ("nirs.cw", "int2od"),
        "od2conc": ("nirs.cw", "od2conc"),
        "extinction_coefficients": ("nirs.common", "get_extinction_coefficients"),
        "channel_distances": ("nirs.common", "channel_distances"),
        "glm": ("models.glm", "fit"),
        "glm_basis_functions": ("models.glm.basis_functions", "Gamma"),
        "glm_design_matrix": ("models.glm.design_matrix", "hrf_regressors"),
        "glm_fit_with_uncertainty": ("models.glm", "fit"),
        "dot": ("dot.head_model", "TwoSurfaceHeadModel"),
        "dot_head_model": ("dot.head_model", "TwoSurfaceHeadModel"),
        "dot_forward_model": ("dot.forward_model", "ForwardModel"),
        "dot_image_recon": ("dot.image_recon", "ImageRecon"),
        "dot_tissue_properties": ("dot.tissue_properties", "get_tissue_properties"),
        "spoc_decomposition": ("sigdecomp.unimodal.spoc", "SPoC"),
        "ica_signal_decomposition": ("sigdecomp.unimodal.ica_ebm", "ICA_EBM"),
        "multimodal_signal_decomposition": ("sigdecomp.multimodal.mspoc", "mSPoC"),
        "synthetic_hrf_generation": ("sim.synthetic_hrf", "build_spatial_activation"),
        "synthetic_artifact_generation": ("sim.synthetic_artifact", "add_artifacts"),
        "epoch_feature_extraction": ("mlutils.features", "epoch_features"),
        "psp_quality_metric": ("sigproc.quality", "psp"),
        "motion_correction_spline": ("sigproc.motion", "spline"),
        "photogrammetry_coregistration": ("geometry.photogrammetry.processors", "ColoredStickerProcessor"),
    }
    operations = []
    for operation, (module_path, symbol) in targets.items():
        try:
            module = importlib.import_module(f"cedalion.{module_path}")
            if callable(getattr(module, symbol, None)):
                operations.append(operation)
            elif limitations is not None:
                limitations.append(f"Missing callable cedalion.{module_path}.{symbol}")
        except Exception as exc:
            if limitations is not None:
                limitations.append(f"{operation} unavailable: {exc}")
    return operations


def get_cedalion_info() -> dict[str, Any]:
    """Get detailed Cedalion information for diagnostics."""
    info = detect_cedalion()

    if info["installed"]:
        try:
            import cedalion
            info["python_package"] = cedalion.__name__
            info["python_file"] = getattr(cedalion, "__file__", "")
        except (ImportError, AttributeError) as e:
            logger.debug("Could not get Cedalion package info: %s", e)

    return info
