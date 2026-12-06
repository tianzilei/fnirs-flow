"""ComBat preflight validation regressions.

Covers the audit findings that preflight merely echoed declared covariates and
site fields, treated missing sites as an ``unknown`` site, and counted run rows
instead of subjects.
"""

from __future__ import annotations

from fnirs_flow.registry.combat_diagnostics import (
    generate_combat_output_manifest,
    validate_combat_preflight,
)


def _manifest(runs):
    return {"subject_session_runs": runs}


def test_every_run_must_declare_a_non_empty_site():
    runs = [{"subject": f"sub-{index:02d}", "site": "site_A"} for index in range(5)] + [
        {"subject": f"sub-{index:02d}", "site": ""} for index in range(5, 12)
    ]

    result = validate_combat_preflight(_manifest(runs), min_samples_per_site=5)

    assert not result.ready
    missing = [risk for risk in result.risks if risk.code == "harmonization-site-missing"]
    assert missing and missing[0].severity == "fatal"
    assert "7/12" in missing[0].message
    assert result.site_summary["missing_site_runs"] == 7
    assert "unknown" not in result.site_summary.get("site_counts", {})


def test_missing_site_is_not_counted_as_a_site_even_when_samples_are_sufficient():
    runs = [{"subject": f"sub-{index:02d}", "site": "site_A"} for index in range(5)] + [
        {"subject": f"sub-{index:02d}"} for index in range(5, 12)
    ]

    result = validate_combat_preflight(_manifest(runs), min_samples_per_site=5)

    assert not result.ready
    assert any(risk.code == "harmonization-site-missing" for risk in result.risks)


def test_declared_covariates_must_be_present():
    runs = [{"subject": f"sub-{index:02d}", "site": "site_A"} for index in range(6)]

    result = validate_combat_preflight(_manifest(runs), biological_covariates=["age", "sex"])

    missing = {risk.risk_id for risk in result.risks}
    assert "combat-missing-covariate-age" in missing
    assert "combat-missing-covariate-sex" in missing
    assert not result.ready
    assert result.covariate_summary["missing_covariate_values"] == {"age": 6, "sex": 6}


def test_present_covariates_pass_and_empty_values_fail():
    present = [{"subject": f"sub-{index:02d}", "site": "site_A", "age": 30 + index, "sex": "F"} for index in range(6)]
    result = validate_combat_preflight(_manifest(present), biological_covariates=["age", "sex"])
    assert result.ready
    assert not [risk for risk in result.risks if risk.risk_id.startswith("combat-missing-covariate")]

    blank = [dict(run, sex="  ") for run in present]
    result = validate_combat_preflight(_manifest(blank), biological_covariates=["age", "sex"])
    assert not result.ready
    assert any(risk.risk_id == "combat-missing-covariate-sex" for risk in result.risks)


def test_site_samples_count_subjects_not_runs():
    runs = [{"subject": "sub-01", "site": "site_A"} for _ in range(6)]

    result = validate_combat_preflight(_manifest(runs), min_samples_per_site=5)

    assert result.site_summary["site_counts"] == {"site_A": 1}
    assert result.site_summary["total_runs"] == 6
    assert result.site_summary["total_subjects"] == 1
    insufficient = [risk for risk in result.risks if risk.code == "harmonization-insufficient-samples"]
    assert insufficient
    assert insufficient[0].severity == "high"


def test_insufficient_samples_maps_to_documented_code_and_severity():
    runs = [{"subject": f"sub-{index:02d}", "site": "site_A"} for index in range(3)]

    result = validate_combat_preflight(_manifest(runs), min_samples_per_site=5)

    risk = next(risk for risk in result.risks if risk.risk_id == "combat-few-samples-site_A")
    assert risk.code == "harmonization-insufficient-samples"
    assert risk.severity == "high"


def test_output_manifest_records_subject_and_run_counts():
    runs = [
        {"subject": "sub-01", "site": "site_A", "age": 30},
        {"subject": "sub-01", "site": "site_A", "age": 30},
        {"subject": "sub-02", "site": "site_B", "age": 31},
    ]
    preflight = validate_combat_preflight(_manifest(runs), biological_covariates=["age"], min_samples_per_site=1)

    manifest = generate_combat_output_manifest(preflight)

    assert manifest.input_site_count == 2
    assert manifest.input_subject_count == 2
    assert manifest.input_run_count == 3
    assert manifest.covariates_preserved == ["age"]
