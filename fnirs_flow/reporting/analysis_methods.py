"""Render a methods narrative and its supporting plain-text settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fnirs_flow.reporting.method_references import Bibliography


@dataclass
class MethodStep:
    atom_id: str
    operation: str
    backend: str
    scope: str
    settings: dict[str, Any]
    references: tuple[str, ...]
    records: list[int] = field(default_factory=list)
    cached: int = 0


def value_text(value: Any) -> str:
    """Keep labels on a single line, including nested contrast definitions."""
    if isinstance(value, dict):
        return ", ".join(f"{value_text(k)} = {value_text(v)}" for k, v in value.items()) or "{}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(value_text(v) for v in value) + "]"
    if value is None:
        return "unspecified"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return " ".join(str(value).split())


def settings_text(values: dict[str, Any]) -> str:
    return "\n".join(f"    {value_text(k)} = {value_text(v)}" for k, v in values.items())


def _filter(p: dict[str, Any]) -> str:
    kind = p.get("filter_type")
    implementation = {"fir": "finite impulse response", "iir": "infinite impulse response",
                      "scipy_butterworth_sos": "Butterworth"}.get(str(p.get("implementation")), "")
    if p.get("design") == "butterworth":
        implementation = "Butterworth"
    if kind == "notch":
        if p.get("freqs"):
            return f"Notch filtering targeted {value_text(p['freqs'])} Hz"
        return "A notch filter was applied"
    if kind == "lowpass" and p.get("h_freq") is not None:
        return f"The signals were low-pass filtered at {value_text(p['h_freq'])} Hz"
    low, high = p.get("l_freq"), p.get("h_freq")
    if low is None or high is None:
        return "The signals were temporally filtered"
    phase = "zero-phase " if p.get("phase") in ("zero", "zero_sosfiltfilt") else ""
    return f"A {phase}{implementation} band-pass filter was applied from {value_text(low)} to {value_text(high)} Hz"


def _contrast(p: dict[str, Any]) -> str:
    contrasts = p.get("contrasts")
    if not isinstance(contrasts, list) or not contrasts:
        return "The contrast estimation step completed"
    expressions = []
    for spec in contrasts:
        if not isinstance(spec, dict):
            expressions.append(value_text(spec))
            continue
        name = value_text(spec.get("name", "contrast"))
        names = spec.get("conditions") or p.get("regressor_names")
        weights = spec.get("weights")
        if isinstance(names, list) and isinstance(weights, list) and len(names) == len(weights):
            terms = [
                f"{value_text(weight)} × {value_text(label)}" for label, weight in zip(names, weights, strict=True)
                if weight != 0
            ]
            if terms:
                name += " (" + " + ".join(terms).replace(" + -", " − ") + ")"
        expressions.append(name)
    return "Linear contrasts were estimated for " + ", ".join(expressions)


def _describe(step: MethodStep) -> tuple[str, str]:
    op, p = step.operation, step.settings
    if op == "hb_stimulus_inference" and p.get("score_mode") == "cbsi":
        text = ""
        if p.get("short_regression") == "nearest":
            text = "Each long pair was adjusted using its nearest short pair. "
        text += ("Exploratory onsets were ranked by HRF template correlation of a CBSI contrast. "
                 "Each pair had to show opposite HbO and HbR response directions")
        if p.get("min_projection_sd", 1.5):
            text += " and meet a within-pair projection amplitude threshold"
        return text, "aide"
    if op == "hb_stimulus_inference" and p.get("short_regression") == "nearest":
        return ("The nearest short pair was regressed before ranking exploratory onsets by "
                "paired HbO and HbR template correlations"), ""
    if op == "studyset_import":
        return "Local reference coordinates were screened in their native spaces before MNI conversion", "nimare"
    if op == "text_term_annotation":
        mode = "TF-IDF weights" if p.get("weighting") == "tfidf" else "counts"
        return f"Unigram and bigram {mode} were calculated using the NiMARE stop list", "nimare"
    if op == "roi_analysis_selection":
        return "Studies with at least one reported focus in the ROI were compared with the eligible remainder", ""
    if op == "roi_term_decoding":
        if p.get("tested_terms"):
            return ("Term prevalence was compared using Neurosynth decoding with separate corrections for each "
                    "direction within one ROI. Sparse terms were reported descriptively"), "neurosynth"
        return "Term prevalence in the ROI and background groups was summarized descriptively", ""

    if op == "read_run":
        rate = f" at {value_text(p['sampling_rate_hz'])} Hz" if "sampling_rate_hz" in p else ""
        return f"The fNIRS signals were sampled{rate}" if rate else "The fNIRS recordings were loaded", ""
    if op == "optical_density":
        return "Light intensity was converted to optical density", ""
    if op == "bad_channel_detection":
        return (
            "Intensity was converted to optical density. Source–detector pairs were flagged when either wavelength "
            "failed quality checks. The thresholds for scalp coupling index (SCI), coefficient of variation and "
            f"signal-to-noise ratio were {value_text(p.get('sci_threshold'))}, "
            f"{value_text(p.get('cv_threshold'))} and {value_text(p.get('snr_threshold'))}, respectively"
        ), "sci"
    if op in {"compute_qc", "sci_check"}:
        threshold = p.get("sci_threshold", p.get("threshold"))
        extra = f" with a threshold of {value_text(threshold)}" if threshold is not None else ""
        return f"Optode coupling was assessed using the scalp coupling index (SCI){extra}", "sci"
    if op == "motion_correction":
        method = str(p.get("method", ""))
        if not method:
            return "Motion correction was applied", ""
        name = {"tddr": "temporal derivative distribution repair", "wavelet": "wavelet thresholding",
                "spline": "spline interpolation", "pca": "principal component analysis",
                "ica": "independent component analysis"}.get(method, value_text(method))
        key = method if method in {"tddr", "wavelet", "spline"} else ""
        return f"Motion artifacts were addressed using {name}", key
    if op == "filtering":
        return _filter(p), ""
    if op == "beer_lambert_law":
        factor = f" with a partial pathlength factor of {value_text(p['ppf'])}" if "ppf" in p else ""
        return ("Changes in oxygenated (HbO) and deoxygenated (HbR) hemoglobin concentrations were estimated "
                f"from optical density using the modified Beer–Lambert law{factor}"), "mbll"
    if op == "short_channel_regression":
        cutoff = value_text(p.get("short_channel_threshold"))
        method = "joint ordinary least squares" if p.get("method") == "joint_ols" else "sequential linear regression"
        return (f"Signals from channels with a source–detector separation below {cutoff} m were used as nuisance "
                f"regressors in {method}"), "short"
    if op == "short_channel_pca_design":
        return (f"The design included {value_text(p.get('n_components'))} principal components derived from "
                "short-separation channels"), ""
    if op == "build_design_matrix":
        hrf = str(p.get("hrf_model", ""))
        name = {"glover": "Glover", "spm": "SPM"}.get(hrf, value_text(hrf))
        conditions = p.get("conditions")
        labels = " for " + ", ".join(map(value_text, conditions)) if isinstance(conditions, list) and conditions else ""
        text = f"Event regressors{labels} were convolved with the {name} hemodynamic response function"
        return text, "glover" if hrf == "glover" else ""
    if op == "first_level_glm":
        model = {"ols": "ordinary least squares", "ar1": "Prais–Winsten estimation with first-order "
                 "autoregressive errors (AR(1))"}.get(str(p.get("noise_model")), "")
        target = "each included channel"
        if "included_channels" in p:
            n = p["included_channels"]
            target = f"{n} of {n + p['excluded_channels']} channels"
        return f"A general linear model (GLM) was fitted to {target}" + (f" using {model}" if model else ""), "glm"
    if op == "roi_output" and "averaged_regions" in p:
        return (f"Channel means were computed for {p['averaged_regions']} of {p['n_rois']} regions of interest"), ""
    if op == "estimate_contrast":
        return _contrast(p), ""
    if op == "block_averaging":
        if "baseline_window" in p and "response_window" in p:
            return (f"Block averages used a baseline window of {value_text(p['baseline_window'])} s and a "
                    f"response window of {value_text(p['response_window'])} s relative to event onset"), ""
        return "Responses were averaged across event blocks", ""
    if op == "group_design_matrix" and p.get("design_type"):
        design = value_text(p["design_type"]).replace("_", " ")
        if p.get("estimator") == "subject_fixed_effect_proxy":
            terms = ", ".join(map(value_text, p.get("random_effects", [])))
            return ("The linear model used fixed-effect indicators for " + terms if terms else
                    "The group analysis used a fixed-effects linear model"), ""
        if p["design_type"] in ("mixed_effects", "repeated_measures"):
            return f"The configured group design was {design}. The fitted estimator was not recorded", ""
        return f"The group design used a {design} model", ""
    if op == "group_fdr":
        family = " across features and contrasts" if p.get("family_scope") == "features_x_contrasts" else ""
        return f"Group p-values were adjusted{family} using the Benjamini–Hochberg procedure", "fdr_bh"
    descriptions = {
        "graph_theory": "Signed clustering used the maximum absolute retained edge weight",
        "graph_theory_metrics": "Signed clustering used the maximum absolute retained edge weight",
        "edge_centric_connectivity": "Pairwise products of standardized signals were correlated across samples",
        "higher_order_connectivity": "Positive violations of triangle closure were averaged over selected frames",
        "triplet_cofluctuation": "Signed standardized triplet products were computed for the selected frames",
        "simplicial_complex": "Triangles satisfying the edge weight constraint were retained",
        "persistent_homology": "First homology was computed over the two-element field in descending weight order",
        "homological_scaffold": "Edge participation was counted across representative cycles",
        "persistence_summary": "First Betti numbers and finite interval entropy were calculated",
        "normative_connectome": "Off-diagonal Fisher-transformed correlations were averaged over the reference cohort",
        "functional_connectivity_similarity": "Seed maps were correlated with reference maps after removing self-pairs",
        "direct_lingam": "DirectLiNGAM estimated an exploratory directed graph",
        "causal_morph": "CausalMorph replaced residuals with simulated noise",
        "dot_adjoint_sensitivity": "Optical sensitivity was estimated from forward and adjoint fluences",
        "cortical_reachability": "Brain coverage was determined by summed sensitivity",
        "dot_spatial_inverse": "A spatially regularized inverse was computed in measurement space",
        "dot_absorption_reconstruction": "Optical density was reconstructed as wavelength-specific absorption changes",
        "dot_spectral_unmixing": "Matched absorption images were unmixed using the extinction matrix",
        "cortical_parcellation": "Covered haemoglobin signals were averaged within parcels",
        "dot_activation_map": "A sample contrast was applied to the concentration images",
        "source_localization_error": "Peak localization error was measured in MNI space",
        "dot_spatial_priors": "Regional peaks supplied spatial priors in MNI coordinates",
        "scalp_pointcloud_registration": "Scalp point clouds were registered",
        "pca_head_model_warping": "A principal component head model was fitted to the scalp geometry",
        "montage_harmonization": "Channel positions were mapped to the MtSi1005 montage",
        "mtrenirs_embedding": "The frozen MtReNIRS encoder processed ten-second windows after run normalization",
        "sensitivity_analysis": "Optical sensitivities were extracted from precomputed SPM Green functions",
        "dcm_fnirs": "An fNIRS dynamic causal model was inverted with SPM",
        "cv_check": "Signal quality was assessed using the coefficient of variation",
        "snr_check": "Signal quality was assessed using the signal-to-noise ratio",
        "hb_stimulus_inference": "Exploratory onset candidates were ranked using paired HbO/HbR template correlations",
        "cardiac_coupling_report": "Optode coupling was assessed in sliding windows over the cardiac band",
        "channel_output": "Contrast estimates were tabulated by channel",
        "roi_output": "Channel estimates were averaged within the specified regions of interest",
        "group_summary": "Estimates were summarized across participants",
        "group_design_matrix": "A group-level design matrix was constructed",
        "group_level_glm": "A group-level general linear model was fitted",
        "group_contrast": "Contrasts were evaluated on the group model",
        "pearson": "Functional connectivity was estimated using Pearson correlations",
    }
    return descriptions.get(op, f"The workflow completed the {value_text(op.replace('_', ' '))} step"), ""


def _additional_details(step: MethodStep) -> str:
    p = step.settings
    if step.operation == "first_level_glm" and p.get("excluded_channels"):
        reasons = []
        for key, reason in (
            ("short_channels_excluded", "short separation"), ("nonfinite_channels", "nonfinite samples"),
        ):
            if count := p.get(key):
                reasons.append(f"{count} channel{'s' if count != 1 else ''} with {reason}")
        return " Exclusions included " + " and ".join(reasons) + "." if reasons else ""
    if step.operation == "compute_qc" and "sd_distance_min" in p and "sd_distance_max" in p:
        return (" Source–detector distances were checked against the range "
                f"{value_text(p['sd_distance_min'])}–{value_text(p['sd_distance_max'])} m.")
    if step.operation == "build_design_matrix" and step.backend == "mne_nirs":
        text = " The design included an intercept"
        if p.get("drift_order"):
            text += f" and polynomial drift terms through order {value_text(p['drift_order'])}"
        if p.get("high_pass"):
            text += f". A {value_text(p['high_pass'])} Hz cutoff set the number of low-frequency cosine regressors"
        return text + "."
    return ""


def _phase(step: MethodStep) -> int:
    """Present parallel branches in reading order, retaining execution order within each stage."""
    return {"data": 0, "analysis": 2, "output": 3, "group": 4}.get(step.scope, 1)


def render_methods(
    summary: str, steps: list[MethodStep], total: int, notes: list[str], versions: list[str],
    *, group_table: str = "", attempt_id: str = "",
) -> str:
    refs = Bibliography()
    body = ["fNIRS analysis methods", summary]
    for backend, label in (("mne_nirs", "MNE-Python"), ("cedalion", "Cedalion")):
        if any(step.backend == backend for step in steps):
            body.append(f"The analysis used {label}{refs.cite(backend)}.")
    sections: dict[str, list[str]] = {}
    details = []
    for step in sorted(steps, key=_phase):
        text, key = _describe(step)
        scope = step.scope
        count = len(step.records)
        coverage = "Group" if scope == "group" else f"{count}/{total}"
        if scope != "group" and count < total:
            text = f"In {count} of {total} recordings, " + text[0].lower() + text[1:]
            coverage += " (rows " + ", ".join(map(str, step.records)) + ")"
        if step.cached:
            coverage += f", {step.cached} cached"
        title = {"group": "Group analysis", "analysis": "Statistical analysis",
                 "output": "Results by channel and region"}.get(scope, "Signal processing and quality control")
        if step.operation in {"studyset_import", "text_term_annotation", "roi_analysis_selection", "roi_term_decoding"}:
            title = "Reference literature and ROI characterization"
        sentence = text + refs.cite(key, step.references) + "." + _additional_details(step)
        sections.setdefault(title, []).append(sentence)
        label = step.atom_id if step.atom_id == step.operation else f"{step.atom_id} ({step.operation})"
        heading = f"{label}  ·  {step.backend}  ·  {coverage}"
        details.append((heading + "\n" + settings_text(step.settings)).rstrip())
    if group_table and not any(s.operation == "group_summary" for s in steps):
        text = ("Channel contrast estimates were averaged within participants before calculating group means "
                "and standard deviations." if group_table == "channel_group_summary.csv"
                else "Regional contrast estimates were summarized across participants.")
        sections.setdefault("Group analysis", []).insert(0, text)
    for heading, sentences in sections.items():
        body.extend([heading, " ".join(sentences)])
    if steps:
        body.extend(["Step parameters", "Coverage counts runs, including completed steps in partial runs. "
                     "Row numbers refer to run order in execution_summary.json. "
                     "Runtime settings take precedence over compiled values.", *details])
    else:
        body.append("No completed analysis steps were recorded.")
    if notes:
        body.extend(["Execution notes", "\n".join(notes)])
    if versions:
        body.extend(["Software versions", ", ".join(versions)])
    if attempt_id:
        body.append(f"Execution ID  {attempt_id}")
    body.append(refs.section())
    return "\n\n".join(body) + "\n"


def render_plan(steps: list[MethodStep]) -> str:
    """Use prospective language for a compiled Flow without an execution record."""
    refs = Bibliography()
    lines = ["Planned fNIRS analysis", "This description covers the compiled plan. "
             "Select a completed run to see the procedures and settings used for its recordings."]
    labels = {
        "read_vendor_processed_hb": "Read vendor-processed hemoglobin time series",
        "regularize_processed_hb_time": "Place the recordings on a regular time grid",
        "compile_processed_hb_designs": "Construct the first-level design matrices",
        "fit_processed_hb_first_level": "Fit channel-wise general linear models",
        "read_run": "Read the fNIRS recordings",
        "optical_density": "Convert light intensity to optical density",
        "compute_qc": "Assess optode coupling with the scalp coupling index",
        "bad_channel_detection": "Check scalp coupling, signal variability and signal-to-noise ratio",
        "motion_correction": "Correct motion artifacts",
        "filtering": "Filter the time series",
        "beer_lambert_law": "Estimate HbO and HbR changes using the modified Beer–Lambert law",
        "short_channel_regression": "Regress out short-separation signals when available",
        "build_design_matrix": "Construct task regressors and model low-frequency drift",
        "first_level_glm": "Fit a first-level general linear model",
        "estimate_contrast": "Estimate linear contrasts",
        "channel_output": "Tabulate estimates by channel",
        "roi_output": "Summarize regions of interest when a channel mapping is available",
    }
    for index, step in enumerate(sorted(steps, key=_phase), 1):
        _, key = _describe(step)
        if step.operation == "fit_processed_hb_first_level":
            key = "glm"
        action = labels.get(step.operation, step.operation.replace("_", " ").capitalize())
        heading = f"{index}  {action}{refs.cite(key, step.references)}"
        lines.append(f"{heading}\n    {step.atom_id}  ·  {step.backend}\n{settings_text(step.settings)}".rstrip())
    return "\n\n".join([*lines, refs.section()]) + "\n"
