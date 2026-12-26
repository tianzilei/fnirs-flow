"""Machine-readable project and release acceptance for processed-Hb analyses."""

from __future__ import annotations

import json
import math
import zipfile
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

from fnirs_flow.data.tabular import read_delimited_rows
from fnirs_flow.infrastructure.filesystem import sha256_file

FROZEN_INPUTS = (
    "fnirs_signal_provenance.csv",
    "analysis_population_manifest.csv",
    "fnirs_events.tsv",
    "contrast_matrix.csv",
)


def _csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    return read_delimited_rows(path, require_header=False)


def _verify_feature_freeze(feature_root: Path) -> tuple[bool, list[str]]:
    manifests = sorted(feature_root.glob("feature_freeze_manifest*.json"))
    if not manifests:
        return False, ["feature_freeze_manifest.json"]
    all_failures = []
    # Freeze histories intentionally preserve multiple identities. Acceptance
    # succeeds when any manifest exactly describes the current artifacts; a
    # filename sort is not a valid proxy for creation order or active identity.
    for manifest_path in manifests:
        failures = []
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            all_failures.append(f"{manifest_path.name}:invalid_json")
            continue
        if not isinstance(manifest, dict) or not isinstance(manifest.get("artifact_sha256", {}), dict):
            all_failures.append(f"{manifest_path.name}:invalid_schema")
            continue
        direct = {
            "feature_table_sha256": feature_root / "channel_window_features.csv.gz",
            "qc_table_sha256": feature_root / "channel_window_qc.csv.gz",
        }
        for key, path in direct.items():
            if not path.is_file() or manifest.get(key) != sha256_file(path):
                failures.append(key)
        for relative, expected in manifest.get("artifact_sha256", {}).items():
            path = feature_root / relative
            if not path.is_file() or sha256_file(path) != expected:
                failures.append(relative)
        for key in ("config_sha256", "input_manifest_sha256", "mapping_sha256"):
            if not manifest.get(key):
                failures.append(key)
        if not failures:
            return True, []
        all_failures.extend(failures)
    return False, sorted(set(all_failures))


def _series_key(row: dict[str, str]) -> tuple[str, str, str, str]:
    return (
        row.get("fnirs_record_id", ""),
        row.get("model_id", ""),
        row.get("channel", ""),
        row.get("chromophore", ""),
    )


def _matches(expected: float, observed: Any, tolerance: float = 0.0) -> bool:
    return (type(observed) in (int, float) and math.isfinite(expected) and math.isfinite(observed)
            and math.isclose(expected, observed, rel_tol=1e-9, abs_tol=tolerance))


def _reconstruct_contrasts(
    estimates: list[dict[str, str]],
    covariance: list[dict[str, str]],
    contrasts: list[dict[str, str]],
    designs: list[dict[str, str]],
) -> dict[str, Any]:
    betas: dict[tuple[str, str, str, str], dict[str, float]] = defaultdict(dict)
    covariances: dict[tuple[str, str, str, str], dict[tuple[str, str], float]] = defaultdict(dict)
    failures: list[dict[str, str]] = []
    regressor_order: dict[tuple[str, str], list[str]] = {}
    try:
        for row in estimates:
            if row.get("calculation_status") == "success":
                coefficients = betas[_series_key(row)]
                if row["regressor"] in coefficients:
                    raise ValueError("DUPLICATE_BETA")
                coefficients[row["regressor"]] = float(row["beta"])
        for row in covariance:
            if row.get("calculation_status") == "success":
                pair = (row["regressor_i"], row["regressor_j"])
                entries = covariances[_series_key(row)]
                if pair in entries:
                    raise ValueError("DUPLICATE_COVARIANCE")
                entries[pair] = float(row["covariance"])
        for row in designs:
            if not row.get("regressor_names_json"):
                continue
            names = json.loads(row["regressor_names_json"])
            identity = (row.get("fnirs_record_id", ""), row.get("model_id", ""))
            if (not isinstance(names, list) or not all(isinstance(n, str) and n for n in names)
                    or len(set(names)) != len(names) or regressor_order.get(identity, names) != names):
                raise ValueError("AMBIGUOUS_DESIGN")
            regressor_order[identity] = names
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        return {"checked": 0, "failures": [{"contrast_id": "", "reason": str(exc)}], "passed": False}
    checked = 0
    seen = set()
    for row in contrasts:
        if row.get("calculation_status") != "success":
            continue
        key = _series_key(row)
        contrast_id = row.get("contrast_id", "")
        names = regressor_order.get((key[0], key[1]), [])
        if not names:
            failures.append({"contrast_id": contrast_id, "reason": "BETA_NOT_FOUND"})
            continue
        try:
            if (key, contrast_id) in seen:
                raise ValueError("DUPLICATE_CONTRAST")
            seen.add((key, contrast_id))
            weights = json.loads(row["weights_json"])
            matrix = weights if weights and isinstance(weights[0], list) else [weights]
            dimension = len(matrix)
            exported_covariance = json.loads(row["covariance_json"])
            exported_estimate = ([float(row["estimate"])] if row.get("estimate")
                                 else json.loads(row["estimate_json"]))
            if (not isinstance(weights, list) or not isinstance(exported_estimate, list)
                    or len(exported_estimate) != dimension or not isinstance(exported_covariance, list)
                    or len(exported_covariance) != dimension
                    or any(not isinstance(v, list) or len(v) != dimension for v in exported_covariance)
                    or any(not isinstance(v, list) or len(v) != len(names) or not any(v) for v in matrix)
                    or (row.get("contrast_dimension") and int(row["contrast_dimension"]) != dimension)):
                raise ValueError("CONTRAST_DIMENSIONS")
            if any(type(w) not in (float, int) or not math.isfinite(w) for component in matrix for w in component):
                raise ValueError("INVALID_WEIGHTS")
            beta = [betas[key][name] for name in names]
            cov = [[covariances[key][(a, b)] for b in names] for a in names]
            if not all(map(math.isfinite, beta)) or not all(math.isfinite(v) for vector in cov for v in vector):
                raise ValueError("NONFINITE_INPUT")
            # Compare at the scale of each value. A fixed absolute tolerance
            # can admit a zero in place of an entire small concentration effect.
            for component, actual in zip(matrix, exported_estimate, strict=True):
                # Evaluate independently in decimal. Two finite binary64
                # factors span fewer than 1300 decimal places end to end.
                with localcontext() as ctx:
                    ctx.prec = 1320
                    expected = float(sum(Decimal(float(w)) * Decimal(b) for w, b in zip(component, beta, strict=True)))
                if not _matches(expected, actual):
                    raise ValueError("VALUE_MISMATCH")
            for i, left in enumerate(matrix):
                for j, right in enumerate(matrix):
                    terms = [u * cov[a][b] * v for a, u in enumerate(left) for b, v in enumerate(right)]
                    # Exported covariance entries are already rounded. Bound
                    # cancellation by the scale of the projected input terms.
                    expected = math.fsum(terms)
                    tolerance = 16 * math.ulp(max(map(abs, terms))) * len(terms)
                    if i == j and (not isinstance(exported_covariance[i][j], (int, float))
                                   or exported_covariance[i][j] <= 0):
                        raise ValueError("NONPOSITIVE_VARIANCE")
                    if not _matches(expected, exported_covariance[i][j], tolerance):
                        raise ValueError("VALUE_MISMATCH")
            checked += 1
        except (KeyError, ValueError, TypeError, IndexError, OverflowError) as exc:
            failures.append({"contrast_id": contrast_id, "reason": str(exc)})
    return {"checked": checked, "failures": failures, "passed": checked > 0 and not failures}


def build_processed_hb_acceptance_report(
    project_dir: str | Path,
    *,
    frozen_root: str | Path | None = None,
    package_path: str | Path | None = None,
) -> dict[str, Any]:
    project = Path(project_dir)
    derivatives = project / "derivatives" / "processed_hb_first_level"
    if not derivatives.exists():
        derivatives = project / "compiled" / "derivatives" / "processed_hb_first_level"
    root = Path(frozen_root) if frozen_root else None
    missing_external = [name for name in FROZEN_INPUTS if root is None or not (root / name).exists()]
    provenance = _csv_rows(derivatives / "input_provenance.csv")
    runs = _csv_rows(derivatives / "run_manifest.csv")
    exclusions = _csv_rows(derivatives / "exclusion_manifest.csv")
    estimates = _csv_rows(derivatives / "first_level_glm_estimates.csv")
    covariance = _csv_rows(derivatives / "first_level_glm_covariance.csv")
    contrasts = _csv_rows(derivatives / "first_level_contrasts.csv")
    designs = _csv_rows(derivatives / "design_matrix_manifest.csv")
    analysis_manifest_path = derivatives / "analysis_manifest.json"
    analysis_manifest = (
        json.loads(analysis_manifest_path.read_text(encoding="utf-8")) if analysis_manifest_path.exists() else {}
    )
    preset_path = project / "compiled" / "processed_hb_preset.json"
    if not preset_path.exists():
        preset_path = project / "processed_hb_preset.json"
    preset = json.loads(preset_path.read_text(encoding="utf-8")) if preset_path.exists() else {}
    scientific_frozen = preset.get("scientific_parameters_frozen") is True

    per_estimand: dict[str, Counter[str]] = defaultdict(Counter)
    successful_series = set()
    for row in estimates:
        key = (row.get("record_pair_id", ""), row.get("model_id", ""), row.get("chromophore", ""))
        if row.get("calculation_status") == "success" and row.get("qc_status") == "pass":
            successful_series.add(key)
    for pair, model, chromophore in successful_series:
        per_estimand[f"{model}:{chromophore}"]["succeeded"] += 1
    for row in exclusions:
        model, chromophore = row.get("model_id", ""), row.get("chromophore", "")
        if model and chromophore:
            per_estimand[f"{model}:{chromophore}"]["failed"] += 1
    contrast_reconstruction = _reconstruct_contrasts(estimates, covariance, contrasts, designs)
    artifact_hashes = analysis_manifest.get("output_artifact_sha256", {})
    artifact_hash_failures = []
    for key, expected in artifact_hashes.items():
        path = derivatives / key
        if not path.exists() or sha256_file(path) != expected:
            artifact_hash_failures.append(key)

    paired = defaultdict(set)
    for pair, model, chromophore in successful_series:
        paired[(pair, model)].add(chromophore)
    unpaired = [f"{pair}:{model}" for (pair, model), values in paired.items() if values != {"hbo", "hbr"}]
    header_decisions = [
        row
        for row in exclusions
        if row.get("reason_code") in {"HEADER_POINT_COUNT_MISMATCH", "HEADER_END_TIME_MISMATCH"}
    ]

    package_audit: dict[str, Any] = {
        "provided": bool(package_path),
        "raw_signal_members": [],
        "absolute_path_records": [],
    }
    feature_root = derivatives / "processed_hb_window_features"
    feature_files = {
        "channel_window_features.csv.gz": feature_root / "channel_window_features.csv.gz",
        "channel_window_qc.csv.gz": feature_root / "channel_window_qc.csv.gz",
        "window_modality_availability.csv": feature_root / "window_modality_availability.csv",
        "channel_annotation_table.csv": feature_root / "channel_annotation_table.csv",
        "input_manifest.csv": feature_root / "input_manifest.csv",
        "feature_dictionary.json": feature_root / "feature_dictionary.json",
        "feature_freeze_manifest.json": next(
            iter(feature_root.glob("feature_freeze_manifest*.json")), feature_root / "feature_freeze_manifest.json"
        ),
    }
    feature_present = any(path.exists() for path in feature_files.values())
    feature_missing = [name for name, path in feature_files.items() if not path.exists()]
    freeze_valid, freeze_failures = _verify_feature_freeze(feature_root)
    feature_checks = {
        "feature_artifacts_complete": feature_present and not feature_missing,
        "feature_freeze_hashes": freeze_valid,
    }
    if package_path:
        with zipfile.ZipFile(package_path) as archive:
            names = archive.namelist()
            package_audit["raw_signal_members"] = [name for name in names if name.upper().endswith("_RE.TXT")]
            absolute_markers = (b":\\", b"C:/", b"/Users/", b"/home/")
            for name in names:
                if name.endswith((".json", ".csv", ".tsv", ".txt")):
                    payload = archive.read(name)
                    if any(marker in payload for marker in absolute_markers):
                        package_audit["absolute_path_records"].append(name)

    expected_counts = analysis_manifest.get("expected_counts", {}) if isinstance(analysis_manifest, dict) else {}
    expected_runs = expected_counts.get("runs")
    expected_local = expected_counts.get("local_inputs")
    expected_header = expected_counts.get("header_warning_decisions")
    checks = {
        "frozen_record_count": expected_runs is None or len(runs) == int(expected_runs),
        "local_input_count": expected_local is None
        or len([row for row in runs if row.get("discovery_status") == "available"]) == int(expected_local),
        "provenance_sha256_for_local_inputs": bool(provenance) and all(row.get("sha256") for row in provenance),
        "header_warning_decisions": expected_header is None
        or len(header_decisions) == int(expected_header)
        and all(row.get("status") in {"pass", "warn", "fail"} for row in header_decisions),
        "per_estimand_counts_present": bool(per_estimand),
        "hbo_hbr_pairing": not unpaired,
        "covariance_and_contrasts_present": bool(covariance) and bool(contrasts),
        "contrast_reconstruction": contrast_reconstruction["passed"],
        "output_artifact_hashes": bool(artifact_hashes) and not artifact_hash_failures,
        "portable_raw_data_free_package": bool(package_path)
        and not package_audit["raw_signal_members"]
        and not package_audit["absolute_path_records"],
        **feature_checks,
    }
    blocked = []
    if missing_external:
        blocked.append({"reason_code": "EXTERNAL_FROZEN_INPUTS_MISSING", "artifacts": missing_external})
    if not scientific_frozen:
        blocked.append({"reason_code": "UNFROZEN_CONFIRMATORY_THRESHOLDS", "preset": str(preset_path)})
    status = (
        "pass"
        if all(checks.values()) and not blocked
        else ("blocked_external_input_missing" if missing_external else "fail")
    )
    return {
        "schema_version": "1.0.0",
        "data_branch": "vendor_processed_hb",
        "status": status,
        "release_ready": status == "pass",
        "checks": checks,
        "blocked": blocked,
        "counts": {"runs": len(runs), "provenance": len(provenance), "header_warning_decisions": len(header_decisions)},
        "per_estimand": {key: dict(value) for key, value in sorted(per_estimand.items())},
        "per_contrast_chromophore": analysis_manifest.get("record_pairs_by_contrast_chromophore", {}),
        "contrast_reconstruction": contrast_reconstruction,
        "artifact_hash_failures": artifact_hash_failures,
        "feature_freeze_hash_failures": freeze_failures,
        "unpaired_successes": unpaired,
        "package_audit": package_audit,
    }


def write_processed_hb_acceptance_report(project_dir: str | Path, output: str | Path, **kwargs: Any) -> Path:
    report = build_processed_hb_acceptance_report(project_dir, **kwargs)
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return target
