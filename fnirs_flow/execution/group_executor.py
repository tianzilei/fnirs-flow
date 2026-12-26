"""Group-scope atom execution and statistical output ownership."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, Protocol

from fnirs_flow.data.participant_tables import (
    ParticipantTable,
    load_participant_table_from_artifacts,
    participant_fingerprint,
    participant_requirement,
)
from fnirs_flow.execution.artifact_writer import write_scientific_result
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.dag_scheduler import DAGScheduler
from fnirs_flow.execution.group_inputs import GroupInputs
from fnirs_flow.execution.group_summary import generate_group_summary
from fnirs_flow.execution.models import AtomExecutionResult, RunExecutionResult


class GroupExecutionHost(Protocol):
    cancel_check: Any

    @staticmethod
    def _path_artifact_summary(
        path: Path,
        outdir: Path,
        *,
        artifact_type: str,
        artifact_id: str,
        atom_id: str = "",
        step_id: str = "",
    ) -> dict[str, Any]: ...


class GroupExecutor:
    """Own group-scope operations, design, GLM, contrasts and summaries."""

    def __init__(self, host: GroupExecutionHost) -> None:
        self.host = host

    def _execute_group_scope_atoms(
        self, dag: dict[str, Any], outdir: Path, inputs: GroupInputs | None = None,
    ) -> list[AtomExecutionResult]:
        atoms = execution_atoms(dag)
        group_atoms = [
            atom
            for atom in atoms
            if atom.get("execution_scope") == "group"
            and (atom.get("operation") or atom.get("atom_type"))
        ]
        if not group_atoms:
            return []
        group_atom_map = {str(atom.get("atom_id", "")): atom for atom in group_atoms}
        declared_layers = [[str(atom_id) for atom_id in layer] for layer in dag.get("execution_layers", [])]
        layers, group_edges = DAGScheduler.project_scope(
            declared_layers, dag.get("edges", []), [str(atom.get("atom_id", "")) for atom in group_atoms],
        )
        ordered_ids = [
            atom_id
            for layer in DAGScheduler.normalize_layers(layers, group_edges)
            for atom_id in layer
        ]
        group_atoms = [group_atom_map[atom_id] for atom_id in ordered_ids]
        results: list[AtomExecutionResult] = []
        state: dict[str, Any] = {}
        outputs: dict[str, Any] = {}
        if inputs is None:
            inputs = GroupInputs.read(outdir / "compiled")
            if inputs.table is None:
                inputs.table = load_participant_table_from_artifacts(outdir)
        compiled_dir = inputs.compiled_dir
        for atom in group_atoms:
            atom_id = atom.get("atom_id") or atom.get("operation", "group_atom")
            operation = atom.get("operation") or atom.get("atom_type", "")
            params = dict(atom.get("parameters", {}))
            result = AtomExecutionResult(
                atom_id=atom_id,
                status="running",
                evidence_refs=atom.get("evidence_refs", []),
                provenance={"operation": operation, "execution_scope": "group"},
            )
            try:
                from fnirs_flow.data.manifest import DataManifest
                from fnirs_flow.data.participant_tables import (
                    ColumnRoleMap,
                    project_combat_manifest,
                    project_covariate_matrix,
                    project_dpf_inputs,
                    project_dyad_structure,
                    project_label_vector,
                    project_outcome_vector,
                    project_pairing_structure,
                    project_site_metadata,
                    read_participant_table,
                    validate_participant_table,
                    write_participant_table_artifacts,
                )

                if operation == "participant_table_input":
                    path = params.get("path") or params.get("table_path")
                    required = participant_requirement(compiled_dir)
                    # A reviewed package can contain a path from another machine.
                    # Use the verified local snapshot after relinking.
                    if not path or required:
                        loaded = inputs.table
                        if loaded is None:
                            raise ValueError("GROUP_METADATA_MISSING: participant_table_input requires path")
                        table = loaded
                    else:
                        roles = ColumnRoleMap(
                            id_column=params.get("id_column", "participant_id"),
                            include_column=params.get("include_column", "include"),
                            group_column=params.get("group_column", "group"),
                            label_column=params.get("label_column", ""),
                            site_column=params.get("site_column", "site"),
                            scanner_column=params.get("scanner_column", "scanner_id"),
                            covariate_columns=list(params.get("covariates", [])),
                        )
                        table = read_participant_table(
                            path,
                            table_kind=params.get("table_kind", "participant"),
                            delimiter=params.get("delimiter", "auto"),
                            encoding=params.get("encoding", "utf-8-sig"),
                            column_role_map=roles,
                        )
                    manifest_path = compiled_dir / "data_manifest.json"
                    manifest = (
                        DataManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
                        if manifest_path.exists()
                        else None
                    )
                    if required and participant_fingerprint(table) != required:
                        raise ValueError("Participant input differs from reviewed package")
                    bundle = write_participant_table_artifacts(table, outdir / "compiled", manifest=manifest)
                    inputs.table = table
                    state["participant_table"] = table
                    result.output_handles = {
                        "participant_table": "ParticipantTable",
                        "rows": len(table.rows),
                        "manifest": bundle.participant_table_manifest.model_dump(),
                    }
                elif operation == "participant_metadata_validate":
                    validate_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if validate_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table to validate")
                    manifest_path = compiled_dir / "data_manifest.json"
                    manifest = (
                        DataManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
                        if manifest_path.exists()
                        else None
                    )
                    report = validate_participant_table(validate_table, manifest)
                    state["participant_validation_report"] = report
                    if not report.is_valid:
                        raise ValueError("; ".join(report.errors))
                    result.output_handles = {"validation_report": report.model_dump()}
                elif operation == "participant_label_projection":
                    label_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if label_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for labels")
                    labels = project_label_vector(label_table, params.get("label_column"))
                    state["labels"] = labels
                    result.output_handles = labels
                elif operation == "participant_site_projection":
                    site_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if site_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for site metadata")
                    site_metadata = project_site_metadata(site_table, params.get("site_column"))
                    state["site_metadata"] = site_metadata
                    result.output_handles = site_metadata
                elif operation == "participant_covariate_projection":
                    covariate_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if covariate_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for covariates")
                    covariates_raw = params.get("covariates", params.get("covariate_columns", []))
                    covariates = list(covariates_raw) if covariates_raw is not None else []
                    covariate_matrix = project_covariate_matrix(covariate_table, [str(column) for column in covariates])
                    state["covariate_matrix"] = covariate_matrix
                    result.output_handles = covariate_matrix
                elif operation == "participant_dpf_projection":
                    dpf_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if dpf_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for DPF projection")
                    dpf_inputs = project_dpf_inputs(
                        dpf_table,
                        age_column=str(params.get("age_column", "age")),
                        wavelength_columns=[str(column) for column in params.get("wavelength_columns", [])],
                    )
                    state["dpf_inputs"] = dpf_inputs
                    result.output_handles = dpf_inputs
                elif operation == "participant_outcome_projection":
                    outcome_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if outcome_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for outcome projection")
                    outcome = project_outcome_vector(
                        outcome_table,
                        str(params.get("outcome_column", "")),
                        outcome_kind=str(params.get("outcome_kind", "behavioral")),
                    )
                    state["outcome_vector"] = outcome
                    result.output_handles = outcome
                elif operation == "localization_projection_import":
                    from fnirs_flow.adapters.localization_import import import_projection_coordinate_csv

                    path = params.get("path") or params.get("csv_path") or params.get("projection_csv")
                    if not path:
                        raise ValueError(
                            "LOCALIZATION_PROJECTION_MISSING: localization_projection_import requires path"
                        )
                    import_result = import_projection_coordinate_csv(
                        path,
                        outdir / "derivatives" / "localization",
                        base_dir=outdir,
                        atom_id=atom_id,
                        coordinate_set_id=str(params.get("coordinate_set_id", "")),
                        coordinate_columns=params.get("coordinate_columns"),
                        label_column=str(params.get("label_column", "")),
                        include_match_statuses=params.get("include_match_statuses"),
                        accuracy_caveat=str(params.get("accuracy_caveat", "not_claimed_to_reproduce_nirsspm_accuracy")),
                        method_id=str(params.get("method_id", operation)),
                        coordinate_stage=str(params.get("coordinate_stage", "unknown")),
                        template_id=str(params.get("template_id", "")),
                        channel_mapping_path=params.get("channel_mapping_path", ""),
                    )
                    state["projected_mni_channels"] = import_result["output"]
                    result.output_handles = import_result["output_handles"]
                    result.provenance.update(import_result["provenance"])
                    result.warnings.extend(import_result["warnings"])
                    result.artifacts.extend(
                        [
                            self.host._path_artifact_summary(
                                path,
                                outdir,
                                artifact_type="ProjectedMNIChannels"
                                if path.name.endswith("_projected_mni_channels.csv")
                                else "ProjectionImportManifest",
                                artifact_id=f"{atom_id}-{path.stem}",
                                atom_id=atom_id,
                                step_id=atom_id,
                            )
                            for path in import_result["artifact_paths"]
                        ]
                    )
                elif operation == "nirs_spm_surface_projection":
                    from fnirs_flow.adapters.nirsspm_projection import run_nirsspm_surface_projection_csv
                    from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256

                    path = params.get("path") or params.get("csv_path") or params.get("head_surface_mni_csv")
                    if not path:
                        raise ValueError("NIRS_SPM_PROJECTION_MISSING: nirs_spm_surface_projection requires path")
                    localization = outdir / "derivatives" / "localization"
                    localization.mkdir(parents=True, exist_ok=True)
                    projection_dir = Path(mkdtemp(prefix="projection-", dir=localization))
                    projection_result = run_nirsspm_surface_projection_csv(
                        path,
                        projection_dir,
                        reference_dir=params.get("reference_dir"),
                        base_dir=outdir,
                        atom_id=atom_id,
                        coordinate_set_id=str(params.get("coordinate_set_id", "")),
                        label_column=str(params.get("label_column", "")),
                        head_coordinate_columns=params.get("head_coordinate_columns"),
                        reference_coordinate_columns=params.get("reference_coordinate_columns"),
                        coordinate_stage=str(params.get("coordinate_stage", "mni_head")),
                    )
                    state["nirsspm_projected_mni"] = projection_result["output"]
                    result.output_handles = projection_result["output_handles"]
                    result.provenance.update(projection_result["provenance"])
                    result.provenance.update(
                        backend_id="core", template_id=atom.get("template_id"),
                        template_definition_sha256=atom.get("template_definition_sha256"),
                        compiled_parameters_sha256=canonical_json_sha256(params),
                    )
                    result.warnings.extend(projection_result["warnings"])
                    result.artifacts.extend(
                        [
                            self.host._path_artifact_summary(
                                path,
                                outdir,
                                artifact_type="NirsspmSurfaceProjection"
                                if path.name.endswith("_nirsspm_surface_projection.csv")
                                else "ProjectionValidationReport",
                                artifact_id=f"{atom_id}-{projection_dir.name}-{path.name}",
                                atom_id=atom_id,
                                step_id=atom_id,
                            )
                            for path in projection_result["artifact_paths"]
                        ]
                    )
                elif operation in {
                    "fnirs_filename_inventory",
                    "nirs_spm_header_inspection",
                    "probe_layout_split",
                }:
                    from fnirs_flow.adapters.nirs_spm_tools import (
                        inspect_nirs_spm_headers,
                        inventory_fnirs_filenames,
                        split_probe_layout_csv,
                    )

                    path = params.get("path") or params.get("source_path")
                    if not path:
                        raise ValueError(f"NIRS_SPM_TOOL_SOURCE_MISSING: {operation} requires path")
                    nirs_spm_tools = {
                        "fnirs_filename_inventory": (
                            inventory_fnirs_filenames,
                            "FnirsFilenameInventory",
                            "filename_inventory",
                        ),
                        "nirs_spm_header_inspection": (
                            inspect_nirs_spm_headers,
                            "NirsspmHeaderInspection",
                            "header_inspection",
                        ),
                        "probe_layout_split": (
                            split_probe_layout_csv,
                            "ProbeLayoutSplit",
                            "probe_layout",
                        ),
                    }
                    tool: Any
                    tool, artifact_type, state_key = nirs_spm_tools[operation]
                    nirs_spm_params = {
                        key: value
                        for key, value in params.items()
                        if key not in {"path", "source_path", "execution_scope", "readiness_status"}
                        and not key.startswith("_")
                    }
                    tool_result = tool(
                        path,
                        outdir / "derivatives" / "data_quality",
                        base_dir=outdir,
                        atom_id=atom_id,
                        **nirs_spm_params,
                    )
                    state[state_key] = tool_result["output"]
                    result.output_handles = tool_result["output"]
                    result.artifacts.extend(
                        [
                            self.host._path_artifact_summary(
                                artifact_path,
                                outdir,
                                artifact_type=artifact_type,
                                artifact_id=f"{atom_id}-{artifact_path.stem}",
                                atom_id=atom_id,
                                step_id=atom_id,
                            )
                            for artifact_path in tool_result["artifact_paths"]
                        ]
                    )
                elif operation == "combat_preflight":
                    combat_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if combat_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no participant table for ComBat preflight")
                    combat_manifest = project_combat_manifest(
                        combat_table,
                        site_column=params.get("site_column"),
                        biological_covariates=[str(column) for column in params.get("biological_covariates", [])],
                    )
                    from fnirs_flow.registry.combat_diagnostics import validate_combat_preflight

                    preflight = validate_combat_preflight(
                        combat_manifest,
                        site_field="site",
                        biological_covariates=combat_manifest["biological_covariates"],
                        min_samples_per_site=params.get("min_samples_per_site", 5),
                    )
                    state["combat_preflight"] = preflight.model_dump()
                    result.output_handles = preflight.model_dump()
                elif operation == "observation_pairing_projection":
                    pairing_table: ParticipantTable | None = state.get(
                        "participant_table"
                    ) or inputs.table
                    if pairing_table is None:
                        raise ValueError("GROUP_METADATA_MISSING: no observation table for pairing")
                    if getattr(pairing_table, "table_kind", "participant") != "observation":
                        raise ValueError(
                            "GROUP_METADATA_MISSING: observation_pairing_projection requires ObservationTable"
                        )
                    from fnirs_flow.data.participant_tables import ObservationTable

                    observation_table = ObservationTable(**pairing_table.model_dump())
                    pairing = project_pairing_structure(observation_table)
                    dyad = project_dyad_structure(observation_table)
                    result.output_handles = {"pairing_structure": pairing, "dyad_structure": dyad}
                elif operation in {"group_design_matrix", "group_summary"}:
                    result.output_handles = {"status": "deferred_to_group_summary"}
                elif operation == "group_level_glm":
                    result.output_handles = {
                        "status": "deferred_to_group_summary",
                        "expected_tables": ["group_glm_results.csv", "group_glm_results.json"],
                    }
                elif operation == "group_contrast":
                    result.output_handles = {
                        "status": "deferred_to_group_summary",
                        "expected_tables": ["contrast_results.csv", "contrast_results.json"],
                        "expected_figures": ["contrast_effects.svg"],
                    }
                elif (
                    (registry := getattr(self.host, "registry", None)) is not None
                    and (spec := registry.get(operation)) is not None
                    and spec.execution_route == "generic_scientific"
                ):
                    from fnirs_flow.adapters.backend_registry import get_registry
                    from fnirs_flow.execution.acquisition_handlers import edge_inputs
                    from fnirs_flow.execution.operation_contracts import OperationContext

                    backend_id = atom.get("backend_id") or "mne_nirs"
                    directory = outdir / "derivatives" / "group"
                    adapter = get_registry().create(backend_id, outdir=directory)
                    params["_inputs"] = edge_inputs(atom_id, group_edges, outputs)
                    if operation == "group_glm_nirs_spm":
                        params["_project_dir"] = getattr(self.host, "_active_project_dir", None)
                    observations = params.get("data", params.get("haemoglobin"))
                    value = registry.execute(operation, OperationContext(adapter, observations, params, self.host))
                    outputs[atom_id] = value
                    result.provenance["backend_id"] = backend_id
                    result.artifacts.append(write_scientific_result(
                        value, atom, directory, outdir, operation, backend_id=backend_id,
                    ))
                    if observer := getattr(self.host, "atom_observer", None):
                        observer(operation, None, params, value)
                else:
                    raise ValueError(f"Unsupported group operation: {operation}")
                if atom.get("template_id") and operation in {
                    "participant_table_input", "participant_metadata_validate", "participant_label_projection",
                    "participant_site_projection", "observation_pairing_projection",
                }:
                    directory = outdir / "derivatives" / "group"
                    result.provenance["backend_id"] = "core"
                    result.artifacts.append(write_scientific_result(
                        result.output_handles, atom, directory, outdir, operation, backend_id="core",
                    ))
                result.status = "completed"
            except (OSError, ValueError, TypeError) as exc:
                result.status = "failed"
                result.error = str(exc)
                result.error_code = "GROUP_EXECUTION_VALIDATION_ERROR"
            results.append(result)
        return results

    def _generate_group_summary(
        self,
        run_results: list[RunExecutionResult],
        outdir: Path,
        *,
        group_config: dict[str, Any] | None = None,
        inputs: GroupInputs | None = None,
    ) -> Path | None:
        return generate_group_summary(
            run_results, outdir, group_config=group_config, cancel_check=self.host.cancel_check,
            participant_input=inputs.table if inputs else None, use_output_inputs=inputs is None,
        )
    def execute_atoms(
        self, dag: dict[str, Any], outdir: Path, *, inputs: GroupInputs | None = None,
    ) -> list[AtomExecutionResult]:
        # Keep the historical host hook available for minimal third-party test
        # doubles and integrations that pass a non-canonical placeholder DAG.
        # Canonical execution always follows the implementation below.
        if "atoms" not in dag and "flow_atoms" not in dag and hasattr(self.host, "_execute_group_scope_atoms"):
            return self.host._execute_group_scope_atoms(dag, outdir)  # type: ignore[no-any-return, attr-defined]
        return self._execute_group_scope_atoms(dag, outdir, inputs)

    def generate_summary(
        self,
        run_results: list[RunExecutionResult],
        outdir: Path,
        *,
        group_config: dict[str, Any] | None = None,
        inputs: GroupInputs | None = None,
    ) -> Path | None:
        if not hasattr(self.host, "group_executor") and hasattr(self.host, "_generate_group_summary"):
            return self.host._generate_group_summary(  # type: ignore[no-any-return, attr-defined]
                run_results, outdir, group_config=group_config
            )
        return self._generate_group_summary(run_results, outdir, group_config=group_config, inputs=inputs)


def finalize_group_model_atoms(results: list[AtomExecutionResult], outdir: Path) -> None:
    """Resolve deferred group atoms against the actual model outputs and diagnostics."""
    directory = outdir / "derivatives" / "group"
    expected = {
        "group_design_matrix": ["group_design_matrix.csv", "group_design_spec.json"],
        "group_level_glm": ["group_glm_results.csv", "group_glm_results.json"],
        "group_contrast": ["contrast_results.csv", "contrast_results.json"],
    }
    for result in results:
        if result.output_handles.get("status") != "deferred_to_group_summary":
            continue
        operation = result.provenance.get("operation")
        if operation == "group_summary":
            targets = [filename for filename in ("group_summary.csv", "channel_group_summary.csv")
                       if (directory / filename).is_file()]
            if targets:
                result.output_handles = {"status": "completed", "tables": targets}
            else:
                result.status = "failed"
                result.error_code = "GROUP_EXECUTION_VALIDATION_ERROR"
                result.error = "No group summary could be calculated from the run results."
                result.output_handles = {"status": "blocked"}
            continue
        targets = expected.get(operation, []) if isinstance(operation, str) else []
        validations = ["group_design_validation.json"]
        if operation != "group_design_matrix":
            validations.append("group_glm_validation.json")
        diagnostics = [
            directory / filename for filename in validations if (directory / filename).is_file()
        ]
        if diagnostics or not targets or any(not (directory / filename).is_file() for filename in targets):
            error = (
                json.loads(diagnostics[0].read_text(encoding="utf-8"))["error"] if diagnostics
                else "Group analysis produced no results for this Atom."
            )
            result.status = "failed"
            result.error_code = "GROUP_EXECUTION_VALIDATION_ERROR"
            result.error = error
            result.output_handles = {"status": "blocked"}
        else:
            result.output_handles = {"status": "completed", "tables": targets}

        summary = directory / "group_feature_summary.json"
        if operation in ("group_level_glm", "group_contrast") and summary.is_file():
            coverage = json.loads(summary.read_text(encoding="utf-8"))
            result.output_handles.update(
                feature_summary=summary.name, total_features=coverage["total_features"],
                estimated_features=coverage["estimated_features"],
            )


def extract_group_config(plan: dict[str, Any], dag: dict[str, Any]) -> dict[str, Any]:
    """Merge group model settings with explicit group-scope atom parameters."""
    base = plan.get("group_model", {})
    config = dict(base) if isinstance(base, dict) else {}
    contrasts: list[dict[str, Any]] = []
    for atom in execution_atoms(dag):
        operation = atom.get("operation") or atom.get("atom_type")
        if operation not in {"group_design_matrix", "group_level_glm", "group_contrast", "group_summary"}:
            continue
        params = atom.get("parameters", {})
        if not isinstance(params, dict):
            raise ValueError(f"Expected group parameters for {operation} to be an object")
        if operation != "group_contrast":
            config.update(params)
            continue
        if "contrasts" in params:
            specs = params["contrasts"]
            if not isinstance(specs, list) or not specs or not all(isinstance(x, dict) for x in specs):
                raise ValueError("CONTRAST_NOT_ESTIMABLE: expected nonempty group contrasts")
            contrasts.extend(specs)
        elif any(params.get(k) for k in ("contrast_expression", "expression", "weights", "weight_matrix", "terms")):
            contrasts.append({
                "name": params.get("contrast_name") or params.get("name") or atom.get("atom_id"),
                "type": params.get("contrast_type") or params.get("type") or "T",
                "expression": params.get("contrast_expression") or params.get("expression", ""),
                "weights": params.get("weights"),
                "weight_matrix": params.get("weight_matrix"),
                "terms": params.get("terms"),
            })
        elif any(params.get(k) for k in ("contrast_name", "contrast_type", "type")):
            raise ValueError("CONTRAST_NOT_ESTIMABLE: missing group contrast definition")
        if "correction_method" in params:
            config["correction_method"] = params["correction_method"]
    if contrasts:
        config["contrasts"] = contrasts
    if "group_covariates" in config:
        values = config["group_covariates"]
        if isinstance(values, str):
            values = [v.strip() for v in values.split(",") if v.strip()]
        if (not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values)
                or len(set(values)) != len(values) or config.get("covariates") not in (None, [], values)):
            raise ValueError("Invalid or conflicting group covariates")
        config["covariates"] = values
    model = config.get("model_type")
    if model not in (None, "", "fixed_effects", "mixed_effects"):
        raise ValueError(f"Unsupported group model_type: {model}")
    kind = config.get("contrast_type")
    if isinstance(kind, str) and kind.upper() in ("T", "F"):
        kind = config["contrast_type"] = kind.upper()
    requested = "mixed_effects" if model == "mixed_effects" else None
    if kind in ("T", "F"):
        specs = config.get("contrasts")
        if (not isinstance(specs, list) or not specs
                or any(not isinstance(c, dict) or str(c.get("type", "T")).upper() != kind for c in specs)):
            raise ValueError(f"Explicit {kind} group contrasts are required")
    elif kind:
        design = "multiple_regression" if kind == "regression" else kind
        if requested and requested != design:
            raise ValueError("Conflicting model_type and contrast_type")
        requested = design
    if requested:
        if config.get("design_type", requested) != requested:
            raise ValueError("Conflicting group design settings")
        config["design_type"] = requested
    return config
