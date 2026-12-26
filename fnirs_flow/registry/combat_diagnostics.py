"""ComBat harmonization diagnostics atom: preflight checks and output manifests.

This module provides precondition validation and diagnostic outputs
for multi-site fNIRS harmonization using ComBat/neuroCombat.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from fnirs_flow.validation.error_codes import ErrorCode, get_error_severity
from fnirs_flow.validation.models import RiskItem


class ComBatPreflightResult(BaseModel):
    """Result of ComBat preflight diagnostics."""

    ready: bool = False
    risks: list[RiskItem] = Field(default_factory=list)
    site_summary: dict[str, Any] = Field(default_factory=dict)
    covariate_summary: dict[str, Any] = Field(default_factory=dict)


class ComBatOutputManifest(BaseModel):
    """Output manifest for ComBat harmonization."""

    harmonization_method: str = "neuroCombat"
    input_site_count: int = 0
    input_subject_count: int = 0
    input_run_count: int = 0
    covariates_preserved: list[str] = Field(default_factory=list)
    site_effects_removed: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)


def _identifier(value: Any) -> str:
    if type(value) not in (str, int, float):
        return ""
    text = str(value).strip()
    return "" if text.casefold() in {"nan", "inf", "+inf", "-inf", "none", "unknown", "n/a"} else text


def _subject_key(run: dict[str, Any]) -> str:
    return (
        _identifier(run.get("subject")) or _identifier(run.get("subject_id"))
        or _identifier(run.get("participant_id"))
    )


def _site_value(run: dict[str, Any], site_field: str) -> str:
    return _identifier(run.get(site_field))


def _covariate_present(run: dict[str, Any], name: str) -> bool:
    value = run.get(name)
    return isinstance(value, bool) or bool(_identifier(value))


def _harmonization_risk(
    *,
    risk_id: str,
    code: ErrorCode,
    message: str,
    suggested_action: str,
    affected_object: str = "",
) -> RiskItem:
    return RiskItem(
        risk_id=risk_id,
        code=code.value,
        severity=get_error_severity(code).value,
        domain="harmonization",
        affected_object=affected_object,
        message=message,
        suggested_action=suggested_action,
    )


def validate_combat_preflight(
    data_manifest: dict[str, Any],
    site_field: str = "site",
    biological_covariates: list[str] | None = None,
    min_samples_per_site: int = 5,
) -> ComBatPreflightResult:
    """Validate preconditions for ComBat harmonization.

    Checks:
    - every run declares a non-empty site field
    - each site has enough distinct subjects (not runs)
    - declared biological covariates are present and non-empty
    - site is not completely confounded with group

    Args:
        data_manifest: Data manifest dict with subject_session_runs
        site_field: Field name for site/device information
        biological_covariates: List of biological covariate names to preserve
        min_samples_per_site: Minimum subjects required per site

    Returns:
        ComBatPreflightResult with risks and readiness status
    """
    result = ComBatPreflightResult()
    if biological_covariates is None:
        biological_covariates = []

    if type(min_samples_per_site) is not int or min_samples_per_site < 1:
        raise ValueError("min_samples_per_site must be a positive integer")
    runs = data_manifest.get("subject_session_runs", [])
    if not isinstance(runs, list):
        runs = []
    run_records = [run for run in runs if isinstance(run, dict)]

    subjects = {_subject_key(run) for run in run_records}
    total_subjects = len(subjects - {""})
    if not run_records or len(run_records) != len(runs) or "" in subjects:
        result.site_summary = {"n_sites": 0, "site_counts": {}, "total_runs": len(runs),
                               "total_subjects": total_subjects}
        result.risks.append(RiskItem(
            risk_id="combat-subjects-missing", severity="fatal", domain="harmonization",
            message="ComBat requires run records with known subject identifiers.",
            suggested_action="Provide a valid participant ID on every run.",
        ))
        return result

    # Check 1: every run must declare a non-empty site. A default "unknown"
    # site would be harmonized as if it were a real site and would satisfy the
    # minimum sample count.
    missing_site_runs = [
        _subject_key(run) for run in run_records if not _site_value(run, site_field)
    ]
    if missing_site_runs:
        result.site_summary = {
            "n_sites": 0,
            "site_counts": {},
            "total_runs": len(run_records),
            "total_subjects": total_subjects,
            "missing_site_runs": len(missing_site_runs),
        }
        result.risks.append(
            _harmonization_risk(
                risk_id="harmonization-site-missing",
                code=ErrorCode.HARMONIZATION_SITE_MISSING,
                affected_object=f"field:{site_field}",
                message=(
                    f"Site field '{site_field}' is missing or empty for "
                    f"{len(missing_site_runs)}/{len(run_records)} runs"
                ),
                suggested_action=(
                    f"Add a non-empty '{site_field}' value for every entry in data_manifest.subject_session_runs"
                ),
            )
        )
        result.ready = False
        return result

    # Check 2: site distribution counts distinct subjects, not run rows.
    subjects_by_site: dict[str, set[str]] = {}
    for run in run_records:
        site = _site_value(run, site_field)
        subjects_by_site.setdefault(site, set()).add(_subject_key(run))
    site_counts = {site: len(subjects) for site, subjects in subjects_by_site.items()}

    result.site_summary = {
        "n_sites": len(site_counts),
        "site_counts": site_counts,
        "total_runs": len(run_records),
        "total_subjects": total_subjects,
        "missing_site_runs": 0,
    }

    # Check 3: minimum subjects (not runs) per site. The severity is the
    # documented high severity for harmonization-insufficient-samples.
    for site, count in site_counts.items():
        if count < min_samples_per_site:
            result.risks.append(
                _harmonization_risk(
                    risk_id=f"combat-few-samples-{site}",
                    code=ErrorCode.HARMONIZATION_INSUFFICIENT_SAMPLES,
                    affected_object=f"site:{site}",
                    message=(
                        f"Site '{site}' has only {count} subjects (minimum: {min_samples_per_site}); "
                        "runs from the same subject do not add independent samples"
                    ),
                    suggested_action="Consider merging similar sites or collecting more subjects",
                )
            )

    # Check 4: declared biological covariates must actually be present.
    missing_covariates: dict[str, list[str]] = {}
    for name in biological_covariates:
        missing = [
            _subject_key(run) for run in run_records if not _covariate_present(run, name)
        ]
        if missing:
            missing_covariates[name] = missing
    result.covariate_summary = {
        "declared_covariates": list(biological_covariates),
        "n_covariates": len(biological_covariates),
        "missing_covariate_values": {name: len(subjects) for name, subjects in missing_covariates.items()},
    }
    for name, missing in missing_covariates.items():
        result.risks.append(
            RiskItem(
                risk_id=f"combat-missing-covariate-{name}",
                severity="fatal",
                domain="harmonization",
                affected_object=f"covariate:{name}",
                message=(
                    f"Biological covariate '{name}' is declared but missing or empty for "
                    f"{len(missing)}/{len(run_records)} runs"
                ),
                suggested_action=(
                    f"Remove '{name}' from biological_covariates or provide a non-empty value for every run"
                ),
            )
        )

    if not biological_covariates:
        result.risks.append(
            RiskItem(
                risk_id="combat-no-covariates",
                severity="medium",
                domain="harmonization",
                message="No biological covariates declared for harmonization",
                suggested_action=("Declare biological covariates (age, sex, etc.) to preserve during harmonization"),
            )
        )

    # Check 5: site-group confounding (if group field available)
    has_group = any("group" in run for run in run_records)
    if has_group and len(site_counts) > 1:
        site_groups: dict[str, set[str]] = {}
        for run in run_records:
            site = _site_value(run, site_field)
            group = run.get("group", "unknown")
            site_groups.setdefault(site, set()).add(str(group))

        # Check if each site has only one group
        confounded = all(len(groups) == 1 for groups in site_groups.values())
        if confounded:
            result.risks.append(
                _harmonization_risk(
                    risk_id="combat-site-confounded",
                    code=ErrorCode.HARMONIZATION_SITE_CONFOUNDED,
                    message="Site is completely confounded with group variable",
                    suggested_action=(
                        "Site and group are perfectly correlated - harmonization may remove biological effects"
                    ),
                )
            )

    # Determine readiness
    fatal = any(r.severity == "fatal" for r in result.risks)
    result.ready = not fatal

    return result


def generate_combat_output_manifest(
    preflight: ComBatPreflightResult,
    harmonization_params: dict[str, Any] | None = None,
) -> ComBatOutputManifest:
    """Generate output manifest after ComBat harmonization."""
    return ComBatOutputManifest(
        input_site_count=preflight.site_summary.get("n_sites", 0),
        input_subject_count=preflight.site_summary.get("total_subjects", 0),
        input_run_count=preflight.site_summary.get("total_runs", 0),
        covariates_preserved=preflight.covariate_summary.get("declared_covariates", []),
        parameters=harmonization_params or {},
    )
