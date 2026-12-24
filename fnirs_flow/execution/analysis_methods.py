"""Join completed step receipts to their own compiled definitions for reporting."""

from __future__ import annotations

import csv
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

import fnirs_flow
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.method_files import METHODS_FILE, PROCESSED_METHODS_FILE, atomic_text, saved_methods_file
from fnirs_flow.execution.models import AtomExecutionResult, RunExecutionResult
from fnirs_flow.flow.operation_parameters import canonical_operation, resolve_builtin_parameters
from fnirs_flow.infrastructure.portability import contains_absolute_local_path
from fnirs_flow.reporting.analysis_methods import MethodStep, render_methods, render_plan, value_text

__all__ = [
    "METHODS_FILE", "PROCESSED_METHODS_FILE", "plan_methods_text", "saved_methods_file", "write_execution_methods",
]

_REPORTS = {"methods_report_generation", "methods_report", "reporting_checklist", "risk_register",
            "project_report", "data_export", "package_export"}
_QC = {"bad_channel_detection", "sci_check", "cv_check", "snr_check"}
_SETTINGS = {
    "studyset_import": "release space_policy study_policy feature_group",
    "text_term_annotation": "text_column weighting min_df max_df",
    "roi_analysis_selection": "roi_mode template_id channel_id x_mm y_mm z_mm radius_mm",
    "roi_term_decoding": "frequency_threshold min_studies inference prior correction",
    "read_run": "recording_index hardware_format",
    "optical_density": "nonpositive_policy",
    "compute_qc": "sci_threshold threshold sd_distance_min sd_distance_max min_sci_pass_rate preset",
    "beer_lambert_law": "ppf spectrum",
    "short_channel_regression": "method short_channel_threshold require_short_channels",
    "build_design_matrix": "conditions excluded_event_conditions hrf_model drift_order high_pass drift_model",
    "first_level_glm": "noise_model nonfinite_policy",
    "estimate_contrast": "contrasts",
    "channel_output": "",
    "roi_output": "aggregation roi_mapping",
    "block_averaging": "baseline_window response_window baseline_correction",
    "filtering": "implementation filter_type freqs l_freq h_freq phase fir_design fir_window pad filter_length "
                 "l_trans_bandwidth h_trans_bandwidth",
    "motion_correction": "method wavelet_level threshold_type spline_segments threshold n_components",
    "sci_check": "l_freq h_freq threshold",
    "bad_channel_detection": "sci_threshold cv_threshold snr_threshold",
    "short_channel_pca_design": "short_channel_threshold n_components",
    "hb_stimulus_inference": ("durations hrf_model polarity min_score min_fraction min_separation_s baseline_s "
                              "support_mode neighborhood_size support_mode_used score_mode min_projection_sd "
                              "short_regression max_short_distance_mm n_short_regressed"),
    "cardiac_coupling_report": "band_low_hz band_high_hz window_seconds step_seconds",
    "group_design_matrix": "design_type factors covariates within_subject_factors",
    "group_level_glm": "covariance permutation_count random_seed",
    "group_contrast": "contrast_type weights weight_matrix",
    "group_summary": "design_type covariance permutation_count",
}
_PRIVATE = {"data", "events", "observations", "raw", "signal", "samples", "outdir", "plan", "artifact_mask",
            "participants", "participant_table", "exclude_subjects", "subject_ids", "records", "rows", "labels",
            "design_matrix", "glm_result", "input_data", "source", "code", "script", "x", "y", "values",
            "groups", "test_groups", "group_labels", "participant_ids", "x_test", "y_test", "nuisance"}


def _public(value: Any) -> Any:
    """Exclude inline data and machine-specific paths, including nested options."""
    if isinstance(value, dict):
        return {str(k): _public(v) for k, v in value.items() if not str(k).startswith("_")
                and str(k).lower() not in _PRIVATE and not contains_absolute_local_path(str(k))
                and not {"path", "file", "uri", "directory", "filename"}.intersection(str(k).lower().split("_"))
                and not any(part in str(k).lower() for part in (
                    "secret", "password", "token", "api_key", "credential",
                ))}
    if isinstance(value, (tuple, list)):
        return [_public(v) for v in value] if len(value) <= 200 else f"({len(value)} entries in the execution DAG)"
    if isinstance(value, str) and ("@" in value or contains_absolute_local_path(value) or len(value) > 500):
        return "(omitted)"
    return value


def _research_settings(settings: dict[str, Any]) -> dict[str, Any]:
    from fnirs_flow.flow.research_parameters import CHOICES, NUMBERS, STRUCTURED

    values = {**(settings["config"] if isinstance(settings.get("config"), dict) else {}), **settings}
    safe = {k: values[k] for k in NUMBERS if type(values.get(k)) in (int, float)}
    for key, options in CHOICES.items():
        if values.get(key) in options:
            safe[key] = values[key]
    if type(values.get("independent_samples")) is bool:
        safe["independent_samples"] = values["independent_samples"]
    if values.get("method") in ("spm_deterministic", "spm_prepared_fisher", "spm_precomputed_mmc"):
        safe["method"] = values["method"]
    for key in sorted(STRUCTURED):
        obj = values.get(key)
        if isinstance(obj, str):
            try:
                obj = json.loads(obj)
            except ValueError:
                continue
        if not isinstance(obj, (list, dict, tuple)):
            continue
        if isinstance(obj, dict) and "array_file" in obj:
            digest = obj.get("sha256")
            if isinstance(digest, str) and len(digest) == 64 and set(digest.lower()) <= set("0123456789abcdef"):
                safe[key + "_sha256"] = digest.lower()
        else:
            data = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
            safe[key + "_count"] = len(obj)
            safe[key + "_sha256"] = sha256(data.encode()).hexdigest()
    return safe


def _step(node: dict[str, Any], atom: AtomExecutionResult | None = None) -> MethodStep:
    provenance = atom.provenance if atom else {}
    declared = str(provenance.get("declared_operation") or node.get("operation") or node.get("atom_type")
                   or provenance.get("operation") or node.get("atom_id"))
    op = declared if declared in _QC else canonical_operation(declared)
    settings = node.get("parameters") or {}
    if not isinstance(settings, dict):
        settings = {}
    if node.get("origin", "builtin") == "builtin":
        try:
            settings = resolve_builtin_parameters(declared, settings)
        except (TypeError, ValueError, OverflowError):
            # Older DAGs may contain options that the current compiler rejects.
            settings = dict(settings)
    from fnirs_flow.execution.scientific_handlers import RESEARCH_OPERATIONS

    if op in RESEARCH_OPERATIONS or op in {"sensitivity_analysis", "dcm_fnirs"}:
        settings = _research_settings(settings)
    elif op in _SETTINGS:
        settings = {k: settings[k] for k in _SETTINGS[op].split() if k in settings}
    else:
        # Unknown operations may bind whole datasets. Only expose scalar tuning options.
        config = settings.get("config")
        tuning = {**(config if isinstance(config, dict) else {}), **settings}
        settings = {k: tuning[k] for k in ("alpha", "threshold", "n_splits", "inner_n_splits", "n_components",
                    "n_permutations", "random_state", "random_seed", "cv_threshold", "snr_threshold")
                    if type(tuning.get(k)) in (int, float)}
        groups = tuning.get("groups")
        if op in {"subject_wise_cross_validation", "cross_validation", "svm", "lda", "decision_tree"} and (
            isinstance(groups, list) and all(isinstance(g, (int, float, str)) for g in groups)
        ):
            settings.update(validation_unit="group", n_groups=len(set(groups)))
    runtime = provenance.get("method_settings", {})
    if atom and op == "read_run":
        settings = {}
    if op == "motion_correction" and runtime.get("method"):
        settings = {}
    settings = {**settings, **runtime}
    if op == "filtering":
        if settings.get("filter_type") != "bandpass":
            settings.pop("l_freq", None)
        if settings.get("filter_type") == "notch":
            settings.pop("h_freq", None)
            settings.setdefault("freqs", [50.0, 100.0])
    if op == "compute_qc" and "sci_threshold" in settings:
        settings.pop("threshold", None)
    evidence = node.get("evidence_refs")
    refs = [node.get("reference"), *(evidence if isinstance(evidence, list) else []),
            *(atom.evidence_refs if atom else [])]
    if op == "hb_stimulus_inference":
        from fnirs_flow.reporting.method_references import REFERENCES

        if settings.get("score_mode") == "cbsi":
            refs.append(REFERENCES["cbsi"].doi)
        else:
            settings.pop("min_projection_sd", None)
        if settings.get("short_regression") == "nearest":
            refs.append(REFERENCES["short"].doi)
        else:
            settings.pop("max_short_distance_mm", None)
    scope = node.get("execution_scope", "run")
    backend = provenance.get("backend_id") or node.get("backend_id") or ("core" if scope == "group" else "unspecified")
    if op == "beer_lambert_law" and backend != "cedalion":
        settings.pop("spectrum", None)
    return MethodStep(
        atom_id=value_text(_public(node.get("atom_id", declared))), operation=value_text(_public(op)),
        backend=value_text(_public(backend)), scope="group" if scope == "group" else str(node.get("category", "")),
        settings=_public(settings), references=tuple(r for r in refs if isinstance(r, str)),
    )


def plan_methods_text(directory: Path) -> str:
    """Generate a prospective description without reading any run's results."""
    dag_path = directory / "execution_dag.json"
    if not dag_path.is_file() or dag_path.is_symlink():
        return ""
    try:
        dag = json.loads(dag_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return ""
    if not isinstance(dag, dict):
        return ""
    steps = [_step(node) for node in execution_atoms(dag)
             if node.get("operation") not in _REPORTS | {"empty_marker", "dataset_discovery"}]
    return render_plan(steps) if steps else ""


def _add_group_settings(steps: list[MethodStep], directory: Path) -> None:
    """Use realized group outputs, including models fitted without an explicit group node."""
    def read(name: str) -> Any:
        path = directory / name
        if path.is_file() and not path.is_symlink():
            return json.loads(path.read_text(encoding="utf-8"))
        return None

    def register(operation: str, settings: dict[str, Any]) -> None:
        matches = [s for s in steps if s.scope == "group" and s.operation == operation]
        if not matches:
            step = MethodStep(operation, operation, "core", "group", {}, ())
            matches.append(step)
            steps.append(step)
        for step in matches:
            step.settings.update(_public(settings))

    design = read("group_design_spec.json")
    if not isinstance(design, dict):
        return
    register("group_design_matrix", {k: design[k] for k in (
        "design_type", "estimator", "group_column", "covariates", "factors", "within_subject_factors", "rank",
        "random_effects",
    ) if k in design})
    if (directory / "group_glm_results.csv").is_file():
        register("group_level_glm", {k: design[k] for k in ("covariance", "permutation_count") if k in design})
    contrasts = read("group_contrasts.json")
    if isinstance(contrasts, list) and contrasts:
        # Subject dummy names can contain real identifiers, even for automatically generated contrasts.
        sensitive = bool(design.get("random_effects") or design.get("design_type") in {
            "mixed_effects", "repeated_measures",
        })
        safe = []
        for i, row in enumerate(contrasts, 1):
            if not isinstance(row, dict):
                continue
            item = {k: row[k] for k in ("type", "weights", "weight_matrix") if row.get(k)}
            item["name"] = f"Contrast {i}" if sensitive else row.get("name", f"Contrast {i}")
            safe.append(item)
        register("group_contrast", {"contrasts": safe})
    correction = directory / "multiple_comparison_results.csv"
    if correction.is_file() and not correction.is_symlink():
        with correction.open(encoding="utf-8-sig", newline="") as stream:
            row = next(csv.DictReader(stream), {})
        if row.get("correction_method") == "fdr_bh":
            register("group_fdr", {"correction_method": "fdr_bh", "family_scope": row.get("family_scope")})


def write_execution_methods(
    destination: Path, dag: dict[str, Any], runs: list[RunExecutionResult],
    group: list[AtomExecutionResult], group_path: Path | None, attempt_id: str,
) -> None:
    definitions = {str(node.get("atom_id")): node for node in execution_atoms(dag)}
    variants: dict[tuple[str, str, str], MethodStep] = {}
    issues: Counter[str] = Counter()
    versions = set()
    quality: dict[str, Counter[str]] = {}

    def collect(atom: AtomExecutionResult, index: int) -> None:
        node = definitions.get(atom.atom_id, {"atom_id": atom.atom_id})
        name = value_text(_public(atom.atom_id))
        if atom.status != "completed":
            reason = f" ({value_text(_public(atom.error_code))})" if atom.error_code else ""
            issues[f"{name} {value_text(atom.status)}{reason}"] += 1
            return
        step = _step(node, atom)
        op = step.operation
        if op in _REPORTS:
            return
        if index == 0:
            step.scope = "group"
        if op == "empty_marker" or atom.provenance.get("empty_processing"):
            issues[f"{name} recorded a marker only"] += 1
            return
        if op == "roi_output" and atom.output_handles.get("n_rois", step.settings.get("n_rois")) == 0:
            issues[f"{name} returned no regions of interest"] += 1
            return
        if op == "roi_output" and step.settings.get("averaged_regions") == 0:
            issues[f"{name} returned no region with an estimable mean"] += 1
            return
        if op == "short_channel_regression" and step.settings.get("applied") is False:
            reason = ("no short channels remained" if not step.settings.get("n_short_channels") else
                      "no usable short-channel signals remained" if not step.settings.get("n_usable_short")
                      else "no usable target channels remained")
            issues[f"{name} was not applied because {reason} "
                   f"(threshold {value_text(step.settings.get('short_channel_threshold'))} m)"] += 1
            return
        if op == "estimate_contrast" and step.settings.get("contrasts") == []:
            issues[f"{name} returned no contrasts"] += 1
            return
        if atom.warnings:
            issues[f"{name} produced warnings (see execution_summary.json)"] += 1
        for package, version in atom.provenance.get("backend_versions", {}).items():
            if package in {"mne", "mne-nirs", "cedalion", "numpy", "scipy", "statsmodels"} and version not in (
                "not installed", "unknown",
            ):
                versions.add(f"{package} {value_text(_public(version))}")
        key = (atom.atom_id, step.backend, json.dumps(step.settings, sort_keys=True))
        entry = variants.setdefault(key, step)
        entry.records.append(index)
        if atom.provenance.get("preprocessing_cache", {}).get("status") == "hit":
            entry.cached += 1

    counts = Counter(run.status for run in runs)
    for index, run in enumerate(runs, 1):
        for atom in run.atom_results:
            collect(atom, index)
        seen = {atom.atom_id for atom in run.atom_results}
        for name in dict.fromkeys([*run.skipped_steps, *run.planned_steps]):
            if name not in seen:
                issues[f"{value_text(_public(name))} skipped or not reached"] += 1
        for name, qc in run.qc_summary.items():
            if isinstance(qc, dict) and all(type(qc.get(k)) is int for k in ("n_bad_channels", "n_channels")):
                quality.setdefault(name, Counter()).update(
                    flagged=qc["n_bad_channels"], assessed=qc["n_channels"],
                )
    for atom in group:
        collect(atom, 0)

    notes = [f"{value_text(_public(name))} flagged {q['flagged']} of {q['assessed']} channel measurements."
             for name, q in quality.items()]
    notes.extend(f"{label} ({count} occurrence{'s' if count != 1 else ''})." for label, count in issues.items())
    recordings = "recording" if len(runs) == 1 else "recordings"
    if any(step.operation in {"studyset_import", "text_term_annotation"} for step in variants.values()):
        recordings = "run" if len(runs) == 1 else "runs"
    software = f"fnirs-flow {fnirs_flow.__version__}"
    if not runs:
        summary = f"{software} ran without individual recordings."
    elif counts["completed"] == len(runs):
        summary = f"Processing completed for {len(runs)} {recordings} with {software}."
    else:
        verb = "was" if counts["skipped"] == 1 else "were"
        summary = (f"{software} processed {len(runs)} selected {recordings}. "
                   f"{counts['completed']} completed, {counts['failed']} failed "
                   f"and {counts['skipped']} {verb} skipped.")
    steps = list(variants.values())
    if group_path:
        try:
            _add_group_settings(steps, group_path.parent)
        except (OSError, csv.Error, ValueError):
            notes.append("Some group model settings could not be read from the output tables.")
    text = render_methods(summary, steps, len(runs), notes, sorted(versions),
                          group_table=group_path.name if group_path else "", attempt_id=value_text(_public(attempt_id)))
    atomic_text(destination, text)
