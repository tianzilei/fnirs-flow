"""fNIRS methods reporting: generate manuscript-ready methods sections."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def generate_methods_section(
    plan: dict[str, Any],
    qc_summary: dict[str, Any] | None = None,
    preprocessing_params: dict[str, Any] | None = None,
    analysis_params: dict[str, Any] | None = None,
    evidence_refs: list[str] | None = None,
) -> str:
    """Generate a methods section for fNIRS manuscript.

    Args:
        plan: Compiled plan dict
        qc_summary: QC metrics summary
        preprocessing_params: Preprocessing parameters
        analysis_params: Analysis parameters
        evidence_refs: List of evidence references

    Returns:
        Methods section text in markdown
    """
    lines = [
        "## Methods",
        "",
        "### Data Acquisition",
        "",
        _format_acquisition(plan),
        "",
        "### Quality Control",
        "",
        _format_qc(qc_summary),
        "",
        "### Preprocessing",
        "",
        _format_preprocessing(preprocessing_params),
        "",
        "### Statistical Analysis",
        "",
        _format_analysis(analysis_params),
        "",
        "### Reproducibility",
        "",
        _format_reproducibility(plan),
    ]

    # Add evidence references if provided
    if evidence_refs:
        lines.extend([
            "",
            "### Evidence References",
            "",
            "The following evidence sources informed the analysis methodology:",
            "",
        ])
        for ref in evidence_refs:
            lines.append(f"- {ref}")

    return "\n".join(lines)


def _format_acquisition(plan: dict[str, Any]) -> str:
    """Format acquisition parameters."""
    acq = plan.get("acquisition", {})
    if not acq:
        return "Acquisition parameters are missing from the compiled plan."

    lines = []
    if acq.get("device"):
        lines.append(f"Data were acquired using a {acq['device']} system.")
    if acq.get("wavelengths"):
        lines.append(f"Wavelengths: {', '.join(str(w) for w in acq['wavelengths'])} nm.")
    if acq.get("sampling_rate"):
        lines.append(f"Sampling rate: {acq['sampling_rate']} Hz.")
    if acq.get("source_detector_distance"):
        lines.append(f"Source-detector distance: {acq['source_detector_distance']} mm.")

    return " ".join(lines) if lines else "Acquisition parameters need to be recorded."


def _format_qc(qc_summary: dict[str, Any] | None) -> str:
    """Format QC reporting."""
    if not qc_summary:
        return "Quality-control results were not supplied."

    lines = []
    if qc_summary.get("sci_threshold") is not None:
        lines.append(f"Scalp Coupling Index (SCI) threshold: {qc_summary['sci_threshold']}")
    if qc_summary.get("n_channels_excluded") is not None:
        lines.append(f"Channels excluded: {qc_summary['n_channels_excluded']}")
    if qc_summary.get("n_subjects_excluded") is not None:
        lines.append(f"Subjects excluded due to data quality: {qc_summary['n_subjects_excluded']}")

    return ". ".join(lines) + "." if lines else "The supplied QC summary lacks reportable metrics."


def _format_preprocessing(params: dict[str, Any] | None) -> str:
    """Format preprocessing methods."""
    if not params:
        return "Preprocessing parameters were not supplied."

    lines = []
    if params.get("motion_correction"):
        lines.append(f"Motion artifacts were corrected using {params['motion_correction']}.")
    if params.get("filter"):
        filt = params["filter"]
        if isinstance(filt, dict) and "l_freq" in filt and "h_freq" in filt:
            lines.append(f"Data were bandpass filtered ({filt['l_freq']}-{filt['h_freq']} Hz).")
    if params.get("mbll"):
        lines.append("Optical density was converted to haemoglobin concentration using the modified Beer-Lambert law.")
    if params.get("short_channel_regression"):
        lines.append("Short-channel regression was applied to remove systemic physiological noise.")

    return " ".join(lines) if lines else "The supplied preprocessing record lacks reportable settings."


def _format_analysis(params: dict[str, Any] | None) -> str:
    """Format analysis methods."""
    if not params:
        return "The statistical model was not specified in the supplied parameters."

    lines = []
    if params.get("hrf_model"):
        hrf = params["hrf_model"]
        lines.append(f"First-level analysis used a {hrf} hemodynamic response function.")
    if params.get("contrasts"):
        contrasts = params["contrasts"]
        if isinstance(contrasts, list):
            lines.append(f"Contrasts: {', '.join(str(c) for c in contrasts)}.")
    if params.get("roi_definition"):
        lines.append("Region-of-interest analysis was performed based on atlas-based parcellation.")

    return " ".join(lines) if lines else "The supplied analysis record lacks reportable settings."


def _format_reproducibility(plan: dict[str, Any]) -> str:
    """Format reproducibility statement."""
    flow = plan.get("flow_id")
    return f"This report draws on the compiled fnirs-flow plan for {flow}." if flow else "Framework: fnirs-flow."


def write_methods_report(
    plan: dict[str, Any],
    outdir: Path,
    qc_summary: dict[str, Any] | None = None,
    preprocessing_params: dict[str, Any] | None = None,
    analysis_params: dict[str, Any] | None = None,
    evidence_refs: list[str] | None = None,
) -> Path:
    """Write methods report to file.

    Args:
        plan: Compiled plan dict
        outdir: Output directory
        qc_summary: QC metrics summary
        preprocessing_params: Preprocessing parameters
        analysis_params: Analysis parameters
        evidence_refs: List of evidence references

    Returns:
        Path to the written file
    """
    content = generate_methods_section(
        plan=plan,
        qc_summary=qc_summary,
        preprocessing_params=preprocessing_params,
        analysis_params=analysis_params,
        evidence_refs=evidence_refs,
    )

    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / "methods_section.md"
    path.write_text(content, encoding="utf-8")
    return path
