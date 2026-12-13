"""Plain-text methods for the independent vendor-processed hemoglobin pipeline."""

from __future__ import annotations

from typing import Any

from fnirs_flow.reporting.analysis_methods import settings_text, value_text
from fnirs_flow.reporting.method_references import Bibliography


def processed_methods(
    manifest: dict[str, Any], rows: dict[str, list[dict[str, Any]]], preset: dict[str, Any],
) -> str:
    refs = Bibliography()
    runs = rows["runs"]
    available = [r for r in runs if r.get("discovery_status") == "available"]
    included = sum(bool(r.get("analysis_included") and r.get("event_primary_eligible")) for r in available)
    count = len(available)
    pairs = {r["record_pair_id"] for r in available if r.get("record_pair_id")}
    missing = len(runs) - count
    excluded = count - included
    lines = [
        "fNIRS analysis methods",
        f"fnirs-flow {manifest['fnirs_flow_version']} received vendor-processed hemoglobin data for "
        f"{count} recording{'s' if count != 1 else ''}. Of {len(runs)} selected "
        f"recording{'s' if len(runs) != 1 else ''}, {missing} {'was' if missing == 1 else 'were'} missing. "
        f"{excluded} available recording{' was' if excluded == 1 else 's were'} excluded. "
        f"{included} {'was' if included == 1 else 'were'} eligible for first-level analysis.",
        "The input consisted of HbO and HbR time series. The vendor's processing preceded this analysis.",
    ]
    if pairs:
        lines.append(f"Available recordings represented {len(pairs)} "
                     f"distinct record pair{'s' if len(pairs) != 1 else ''}.")
    retained = {row["fnirs_record_id"] for row in rows["contrasts"]
                if row.get("fnirs_record_id") and row.get("calculation_status") == "success"
                and row.get("qc_status") == "pass"}
    if any(row.get("fnirs_record_id") for row in rows["contrasts"]):
        lines.append(f"Recordings with at least one contrast passing quality control  {len(retained)}.")
    time_settings = {
        (row["interpolation_method"], row["target_sfreq_hz"]) for row in rows["provenance"]
        if row.get("regularized") and row.get("interpolation_method") and row.get("target_sfreq_hz")
    }
    if time_settings:
        interpolation = ", ".join(f"{value_text(method)} interpolation at {rate:.6g} Hz"
                            for method, rate in sorted(time_settings))
        lines.append(f"Time series were placed on a regular sampling grid using {interpolation}.")
    if rows["events"]:
        included = sum(bool(event.get("design_included")) for event in rows["events"])
        lines.append(f"The event audit identified {included} eligible, nonduplicate events "
                     f"among {len(rows['events'])} entries.")
    models = sorted({row["model_id"] for row in rows["designs"]})
    if models:
        lines.append("Design matrices")
        if "glm_conditions_canonical_td_v1" in models:
            lines.append("Condition regressors used the Glover hemodynamic response function and its temporal "
                         f"derivative{refs.cite('glover')}.")
        if "glm_event_order_linear_canonical_td_v1" in models:
            lines.append("Event-order scores increased linearly from −1 to 1. The design included unweighted "
                         "and score-weighted responses convolved with the Glover response function"
                         f"{refs.cite('glover')} and their temporal derivatives.")
        if "fir_post_event_0_30_10s_v1" in models:
            lines.append("A finite impulse response model pooled events in three 10 s bins covering the first "
                         "30 s after event offset.")
        columns = sorted({(row["model_id"], value_text(row["regressor_names_json"])) for row in rows["designs"]
                          if row.get("regressor_names_json")})
        if columns:
            lines.append("Design-matrix columns in model order\n" +
                         "\n".join(f"    {model}  ·  {names}" for model, names in columns))
    estimates = [row for row in rows["estimates"] if row.get("calculation_status") == "success"]
    if estimates:
        solvers = sorted({row["solver_effective"] for row in estimates})
        methods = {"ols": "ordinary least squares", "ar1": "Prais–Winsten AR(1) estimation",
                   "ar1_irls": "AR(1) prewhitening with Huber iteratively reweighted least squares"}
        labels = ", ".join(methods.get(s, s) for s in solvers)
        signals = ", ".join(sorted({row["chromophore"] for row in estimates}))
        lines.extend(["Statistical analysis",
                      f"Channel-wise general linear models were fitted separately for {signals}{refs.cite('glm')}. "
                      f"Estimation used {labels}{refs.cite('ar_irls' if 'ar1_irls' in solvers else '')}."])
        covariance = sorted({row["covariance_method"] for row in estimates if row.get("covariance_method")})
        if covariance:
            lines.append("Covariance estimators used in successful fits  " + ", ".join(covariance))
        if any(row.get("absolute_unit_verified") is False for row in estimates):
            lines.append("Absolute concentration units were unverified.")
    else:
        lines.append("No successful first-level coefficient estimates were recorded.")
    contrasts = sorted({(row["model_id"], row["contrast_id"], row["statistic_type"], value_text(row["weights_json"]))
                        for row in rows["contrasts"] if row.get("calculation_status") == "success"})
    for label, table in (("coefficient estimates", "estimates"), ("contrast estimates", "contrasts")):
        calculated = [r for r in rows[table] if r.get("calculation_status") == "success"]
        passed = sum(r.get("qc_status") == "pass" for r in calculated)
        if calculated:
            lines.append(f"Of {len(calculated)} calculated {label}, {passed} passed quality control "
                         f"and {len(calculated) - passed} did not pass.")
    if contrasts:
        lines.append("Calculated contrasts and weights in design-matrix column order (before quality exclusions)")
        lines.extend(f"{model}  ·  {name}  ·  {test}  ·  {weights}" for model, name, test, weights in contrasts)
    features = rows.get("window_features", [])
    if features:
        windows = sorted({(row["window_start_s"], row["window_end_s"]) for row in features})
        ranges = ", ".join(f"{start:g}–{end:g} s" for start, end in windows[:30])
        if len(windows) > 30:
            ranges += f" and {len(windows) - 30} more windows in channel_window_features.csv.gz"
        names = ", ".join(sorted({row["feature_name"] for row in features}))
        lines.append(f"Channel features ({names}) were evaluated over the following time windows in seconds. "
                     f"{ranges}.")
    drift = (preset.get("design_models") or {}).get("drift_order", 0)
    lines.extend(["Analysis settings", f"    Polynomial drift order = {drift}"])
    for key in ("time_regularization", "design_gates", "solver", "solver_config", "covariance_config", "qc_gates",
                "solver_requested_effective", "record_status_counts", "reason_code_counts"):
        if isinstance(manifest.get(key), dict) and manifest[key]:
            lines.append(key.replace("_", " ").capitalize() + "\n" + settings_text(manifest[key]))
    if features:
        lines.append("Window quality control\n" + settings_text(preset.get("window_qc", {})))
    lines.append("The full design, contrast and exclusion records are in design_matrix_manifest.csv, "
                 "first_level_contrasts.csv and exclusion_manifest.csv.")
    versions = [f"{name} {manifest[name]}" for name in ("mne", "numpy", "scipy", "statsmodels") if name in manifest]
    if versions:
        lines.extend(["Software versions", ", ".join(versions)])
    lines.append(refs.section())
    return "\n\n".join(lines) + "\n"
