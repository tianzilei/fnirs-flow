"""Execute one run's atom graph through registry-backed operation dispatch."""

from __future__ import annotations

import logging
import warnings
from collections.abc import Callable
from contextlib import ExitStack, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Protocol, cast

from fnirs_flow.adapters.backend_worker_profiles import worker_profiles
from fnirs_flow.execution.artifact_writer import (
    path_artifact_summary,
    publish_scientific_document,
    write_scientific_result,
)
from fnirs_flow.execution.artifacts import ArtifactRecord
from fnirs_flow.execution.backend_worker_router import BackendWorker, BackendWorkerRouter, WorkerValue
from fnirs_flow.execution.builtin_handlers import read_recording
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.dag_scheduler import bind_named_result_inputs, schedule_run_atoms
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.method_details import method_details, provenance_offset
from fnirs_flow.execution.models import AtomExecutionResult, RunExecutionResult
from fnirs_flow.execution.operation_contracts import (
    PRIMARY_OBSERVATION_PORTS,
    OperationContext,
    canonical_operation,
    resolve_atom_backend_id,
)
from fnirs_flow.execution.operation_dispatcher import OperationDispatcher
from fnirs_flow.execution.operations import OperationRegistry
from fnirs_flow.execution.python_atoms import bind_python_source
from fnirs_flow.flow.operation_parameters import resolve_builtin_parameters
from fnirs_flow.infrastructure.preprocessing_cache import OPERATIONS as CACHE_OPERATIONS
from fnirs_flow.infrastructure.preprocessing_cache import CacheStep, SourceFingerprint
from fnirs_flow.settings import Settings

logger = logging.getLogger(__name__)

_EXPLICIT_READERS = frozenset({
    "bids_import", "kernel_reader", "nirx_reader", "hitachi_reader", "iss_reader", "techen_reader",
})
_REPORT_OPERATIONS = frozenset({"methods_report_generation", "methods_report", "reporting_checklist", "risk_register"})


class RunDAGHost(Protocol):
    registry: OperationRegistry
    dispatcher: OperationDispatcher
    _active_project_dir: Path | None
    _active_attempt_id: str
    _active_blas_threads: int
    runtime_settings: Settings
    preprocessing_cache_project: Path | None
    atom_observer: Callable[[str, Any, dict[str, Any], Any], None] | None

    def _check_cancelled(self) -> None: ...

    def _emit_progress(self, event_type: str, **details: Any) -> None: ...

    def _inject_edge_dependencies(
        self,
        atom_id: str,
        atom: dict[str, Any],
        params: dict[str, Any],
        state: dict[str, Any],
        predecessors: set[str],
        atom_map: dict[str, dict[str, Any]],
    ) -> None: ...

    def _inject_dependencies(
        self,
        atom: dict[str, Any],
        params: dict[str, Any],
        state: dict[str, Any],
    ) -> None: ...

    def _dispatch_preprocessing(
        self,
        adapter: Any,
        raw: Any,
        operation: str,
        params: dict[str, Any],
    ) -> Any: ...

    def _dispatch_analysis(
        self,
        adapter: Any,
        raw: Any,
        operation: str,
        params: dict[str, Any],
    ) -> Any: ...

    def _extract_channel_list(self, channel_output: Any) -> list[dict[str, Any]]: ...

    def _extract_roi_list(self, roi_output: Any) -> list[dict[str, Any]]: ...

    def _append_adapter_artifacts(
        self,
        run_result: RunExecutionResult,
        atom_result: AtomExecutionResult | None,
        records: list[ArtifactRecord],
        outdir: Path,
    ) -> None: ...


def execute_run_dag(
    host: RunDAGHost,
    run_ctx: RunContext,
    dag: dict[str, Any],
    outdir: Path,
    run_result: RunExecutionResult,
    continue_on_failure: bool = True,
    *,
    lifecycle: ExitStack,
) -> None:
    """Bind each ready atom to its inputs and collect the run results."""
    from fnirs_flow.adapters.backend_registry import LazyAdapterPool, get_registry

    # Get backend registry and adapter pool
    registry = get_registry()
    adapter_pool = LazyAdapterPool(registry)

    # Determine the default backend for data reading from run-scope atoms.
    # Group operations commonly use core, which cannot read SNIRF data.
    atoms_list = execution_atoms(dag)
    run_atoms = [atom for atom in atoms_list if atom.get("execution_scope", "run") == "run"]
    if not run_atoms:
        run_result.status = "completed"
        return
    read_atom = next(
        (
            atom
            for atom in run_atoms
            if canonical_operation(str(atom.get("operation") or atom.get("atom_type", ""))) == "read_run"
        ),
        None,
    )
    fallback_atom = next(
        (atom for atom in run_atoms if atom.get("backend_id") not in {None, "", "core"}),
        None,
    )
    default_backend_id = str((read_atom or {}).get("backend_id") or (fallback_atom or {}).get("backend_id")
                             or "mne_nirs")

    # Create run output directory
    run_outdir = outdir / run_ctx.run_id
    run_outdir.mkdir(parents=True, exist_ok=True)

    # Get the default adapter for data reading
    adapter_kwargs = {
        "subject": run_ctx.subject,
        "session": run_ctx.session,
        "task": run_ctx.task,
        "run": run_ctx.run,
        "outdir": run_outdir,
    }
    from fnirs_flow.execution.acquisition_handlers import OPERATIONS as acquisition_operations
    from fnirs_flow.execution.acquisition_handlers import AcquisitionAdapter, edge_inputs
    from fnirs_flow.execution.scientific_handlers import RESEARCH_OPERATIONS
    from fnirs_flow.registry.meta_templates import META_OPERATIONS

    core_operations = acquisition_operations | META_OPERATIONS
    acquisition_adapter = AcquisitionAdapter(run_outdir)
    # Self-contained inputs never need an implicit optical read.
    from fnirs_flow.execution.project_inputs import standalone_kind

    explicit_acquisition = standalone_kind(dag) is not None or any(
        str(atom.get("operation")) in _EXPLICIT_READERS | {
            "omm_reader", "brainstorm_digitize_import", "nirs_spm_spatial_registration",
            "nirs_spm_anatomical_labeling",
            "nirs_spm_spatial_registration_projection",
        }
        for atom in run_atoms
    ) and not any(canonical_operation(str(atom.get("operation"))) == "read_run" for atom in run_atoms)
    router = BackendWorkerRouter(
        worker_profiles(host.runtime_settings), lifecycle, adapter_kwargs, host._check_cancelled,
        host._active_blas_threads,
    )
    cache_project = host.preprocessing_cache_project or host._active_project_dir or outdir
    cache_root = cache_project.resolve() / "work" / "preprocessing-cache"
    source = (
        SourceFingerprint.read(run_ctx.data_path)
        if host.runtime_settings.preprocessing_cache and not explicit_acquisition and host.atom_observer is None
        and any(resolve_atom_backend_id(atom, default_backend_id) == "mne_nirs" for atom in run_atoms)
        else None
    )
    data_path = str(Path(run_ctx.data_path).absolute())

    def read_input(
        backend_id: str, read_definition: dict[str, Any],
    ) -> tuple[Any, list[ArtifactRecord], dict[str, Any], str, list[str]]:
        worker = router.get(backend_id)
        options = {k: v for k, v in (read_definition.get("parameters") or {}).items()
                   if k in ("recording_index", "hardware_format")}
        cache = None if source is None or backend_id != "mne_nirs" else CacheStep(
            cache_root, source, "read_run", dict(read_definition.get("parameters", {})),
            profile=str(worker.profile.python) if worker else "local",
            dependency_profile=read_definition.get("dependency_profile_id") or "",
            threads=host._active_blas_threads,
        )
        if worker:
            offset = len(worker.records)
            value = worker.execute("read_run", data_path, options, cache)
            records = worker.records[offset:]
        else:
            local = adapter_pool.get(backend_id, **adapter_kwargs)
            start = provenance_offset(local)
            with cache.activate() if cache else nullcontext():
                value = read_recording(local, run_ctx.data_path, options)
            records = local.artifacts.all() if hasattr(local, "artifacts") else []
        details = _step_provenance(cache, worker)
        if worker is None:
            details.update(_adapter_details(local, start, "read_run", value, options))
        return value, records, details, cache.key if cache else "", worker.warnings if worker else []

    # Acquisition readers own their input decoding and need no MNE instance.
    raw: Any = run_ctx.data_path
    initial_artifacts: list[ArtifactRecord] = []
    read_provenance: dict[str, Any] = {}
    raw_key = ""
    read_warnings: list[str] = []
    if not explicit_acquisition:
        raw, initial_artifacts, read_provenance, raw_key, read_warnings = read_input(
            default_backend_id, read_atom or {},
        )

    layers, atom_map, dep_map = schedule_run_atoms(dag, atoms_list, run_atoms)
    run_atom_id_set = {str(atom['atom_id']) for atom in run_atoms}
    edges_list = dag.get('edges', [])
    # Old discovery-only flows already had their recording loaded by the run host.
    legacy_discovery_raw = {
        str(atom["atom_id"]): raw
        for atom in run_atoms
        if not explicit_acquisition
        and (atom.get("operation") or atom.get("atom_type")) == "dataset_discovery"
    }

    # Track intermediate results: atom_id -> result
    intermediate_state: dict[str, Any] = {
        "raw": raw,
        "data_path": run_ctx.data_path,
        "events_path": run_ctx.events_path,
    }
    raw_outputs: dict[str, Any] = {}
    raw_keys: dict[str, str] = {}
    if read_atom is None and initial_artifacts and default_backend_id in router.profiles:
        host._append_adapter_artifacts(run_result, None, initial_artifacts, outdir)
    unavailable_atoms: set[str] = set()

    # Execute layer by layer
    for layer in layers:
        for atom_id in layer:
            host._check_cancelled()
            current_atom = atom_map.get(atom_id)
            if not current_atom:
                continue

            atom = current_atom
            declared_operation = str(atom.get("operation") or atom.get("atom_type", ""))
            operation = canonical_operation(declared_operation)
            params = dict(atom.get("parameters", {}))
            category = atom.get("category", "")
            execution_scope = atom.get("execution_scope", "run")
            if execution_scope != "run":
                continue
            predecessors = dep_map.get(atom_id, set())

            blocked_by = sorted(predecessors & unavailable_atoms | (predecessors - run_atom_id_set))
            if blocked_by:
                run_result.atom_results.append(
                    AtomExecutionResult(
                        atom_id=atom_id,
                        status="skipped",
                        warnings=[
                            "Skipped because upstream atoms did not produce usable output: " + ", ".join(blocked_by)
                        ],
                    )
                )
                unavailable_atoms.add(atom_id)
                host._emit_progress(
                    "atom_completed",
                    run_id=run_ctx.run_id,
                    atom_id=atom_id,
                    status="skipped",
                )
                continue

            raw_candidate_ids = [pred for pred in sorted(predecessors) if pred in raw_outputs]
            primary_raw_ids = {
                edge["source"] for edge in edges_list
                if edge["target"] == atom_id and edge.get("target_handle") in PRIMARY_OBSERVATION_PORTS
                and edge["source"] in raw_outputs
            }
            if primary_raw_ids:
                raw_candidate_ids = sorted(primary_raw_ids)
            raw_candidates = [raw_outputs[pred] for pred in raw_candidate_ids]
            if raw_candidates and any(candidate is not raw_candidates[0] for candidate in raw_candidates[1:]):
                message = (
                    f"Atom '{atom_id}' has ambiguous Raw inputs from: {raw_candidate_ids}; "
                    "add an explicit merge atom"
                )
                run_result.atom_results.append(
                    AtomExecutionResult(
                        atom_id=atom_id,
                        status="failed",
                        error=message,
                        error_code="EXECUTION_VALIDATION_ERROR",
                        provenance={"predecessor_atom_ids": raw_candidate_ids},
                    )
                )
                unavailable_atoms.add(atom_id)
                host._emit_progress(
                    "atom_completed",
                    run_id=run_ctx.run_id,
                    atom_id=atom_id,
                    status="failed",
                    error=message,
                )
                if not continue_on_failure:
                    return
                continue
            raw_input = raw_candidates[0] if raw_candidates else raw
            input_key = raw_keys.get(raw_candidate_ids[0], "") if raw_candidate_ids else raw_key
            intermediate_state["raw"] = raw_input

            # Data loading happens before DAG dispatch, but it still receives
            # a first-class atom result so the UI can show its derivative files.
            if category == "data" and operation in {"dataset_discovery", "read_run"}:
                is_read_atom = operation == "read_run"
                backend_id = resolve_atom_backend_id(atom, default_backend_id)
                data_value, records, details, data_key = raw, initial_artifacts, read_provenance, raw_key
                reader_warnings = read_warnings
                if is_read_atom and (backend_id != default_backend_id or atom_id != (read_atom or {}).get("atom_id")):
                    data_value, records, details, data_key, reader_warnings = read_input(backend_id, atom)
                data_result = AtomExecutionResult(
                    atom_id=atom_id,
                    status="completed" if is_read_atom else "skipped",
                    output_handles={"data": _value_type(data_value)} if is_read_atom else {},
                    warnings=reader_warnings if is_read_atom else ["Handled during project data discovery."],
                    evidence_refs=atom.get("evidence_refs", []),
                    provenance={
                        "predecessor_atom_ids": sorted(predecessors),
                        "operation": operation,
                        "declared_operation": declared_operation,
                        "backend_id": backend_id,
                        **(details if is_read_atom else {}),
                    },
                )
                if is_read_atom:
                    matching_records = [record for record in records if record.step_id == "read_run"]
                    host._append_adapter_artifacts(
                        run_result,
                        data_result,
                        matching_records,
                        outdir,
                    )
                run_result.atom_results.append(data_result)
                intermediate_state[atom_id] = (
                    {"data": data_value, "raw_data": data_value}
                    if is_read_atom else {"status": data_result.status, "data": None}
                )
                # Dataset discovery produces metadata, not signal data.  Only
                # an explicit read atom may introduce a Raw branch into the
                # run DAG.  Treating every data-category predecessor as Raw
                # creates false fan-in conflicts at downstream joins.
                if is_read_atom:
                    # Different records can use the same adapter. Bind the value
                    # and cache lineage returned by this particular read.
                    raw_outputs[atom_id] = data_value
                    raw_keys[atom_id] = data_key
                host._emit_progress(
                    "atom_completed",
                    run_id=run_ctx.run_id,
                    atom_id=atom_id,
                    status=data_result.status,
                )
                continue

            atom_result = AtomExecutionResult(
                atom_id=atom_id,
                status="running",
                evidence_refs=atom.get("evidence_refs", []),
                provenance={
                    "predecessor_atom_ids": sorted(predecessors),
                    "operation": operation,
                    "declared_operation": declared_operation,
                    "backend_id": resolve_atom_backend_id(atom, default_backend_id),
                },
            )
            host._emit_progress(
                "atom_started",
                run_id=run_ctx.run_id,
                atom_id=atom_id,
            )

            if not host.registry.has(declared_operation) and not host.registry.has(operation):
                atom_result.status = "failed"
                atom_result.error = f"Unregistered operation: {declared_operation}"
                atom_result.error_code = "UNREGISTERED_OPERATION"
                run_result.atom_results.append(atom_result)
                unavailable_atoms.add(atom_id)
                host._emit_progress(
                    "atom_completed",
                    run_id=run_ctx.run_id,
                    atom_id=atom_id,
                    status=atom_result.status,
                )
                if not continue_on_failure:
                    return
                continue

            if operation == "empty_marker":
                marker = {
                    "status": "empty",
                    "operation": operation,
                    "category": category,
                    "no_op": True,
                    "predecessor_atom_ids": sorted(predecessors),
                    "state_marker": params.get("state_marker") or f"empty_{category or atom_id}",
                }
                intermediate_state[atom_id] = marker
                raw_outputs[atom_id] = raw_input
                raw_keys[atom_id] = input_key
                atom_result.status = "completed"
                atom_result.output_handles = {
                    "marker": marker,
                    "data": type(raw_input).__name__,
                }
                atom_result.provenance.update(
                    {
                        "empty_processing": True,
                        "backend_id": "none",
                    }
                )
                atom_result.warnings.append("Empty marker only updates state metadata; no processing was run.")
                run_result.atom_results.append(atom_result)
                host._emit_progress(
                    "atom_completed",
                    run_id=run_ctx.run_id,
                    atom_id=atom_id,
                    status=atom_result.status,
                )
                continue

            adapter: Any = None
            worker = None
            cache = None
            artifact_offset = 0
            result = None
            caught_warnings: list[warnings.WarningMessage] = []
            try:
                if declared_operation == "connectivity_analysis":
                    # A saved legacy DAG can bypass the current compiler.
                    effective_parameters = resolve_builtin_parameters(declared_operation, params)
                    params = dict(effective_parameters)
                    atom = {
                        **atom,
                        "parameters": effective_parameters,
                        "parameter_sources": {
                            key: source for key, source in atom.get("parameter_sources", {}).items()
                            if key in effective_parameters
                        },
                    }
                with warnings.catch_warnings(record=True) as caught, ExitStack() as cleanup:
                    warnings.simplefilter("always", RuntimeWarning)
                    bind_named_result_inputs(atom_id, operation, params, intermediate_state, edges_list)
                    # Inject outputs only from this atom's actual DAG predecessors.
                    host._inject_edge_dependencies(
                        atom_id,
                        atom,
                        params,
                        intermediate_state,
                        predecessors,
                        atom_map,
                    )
                    # Retain legacy/default injections for event parsing and old DAGs.
                    host._inject_dependencies(atom, params, intermediate_state)

                    # Get the appropriate adapter for this atom (MethodAtom-level)
                    atom_backend_id = resolve_atom_backend_id(atom, default_backend_id)
                    if operation in core_operations:
                        adapter = acquisition_adapter
                    else:
                        worker = router.get(atom_backend_id)
                        if worker is None:
                            adapter = adapter_pool.get(atom_backend_id, **adapter_kwargs)
                    artifact_offset = (
                        len(worker.records) if worker else len(adapter.artifacts.all())
                        if hasattr(adapter, "artifacts") else 0
                    )
                    if worker:
                        worker.warnings = []
                    bind_python_source(atom, params)
                    params["_inputs"] = edge_inputs(
                        atom_id, edges_list, intermediate_state,
                        strict_sources={str(a["atom_id"]) for a in run_atoms
                                        if a.get("operation") in core_operations},
                        legacy_discovery_raw=legacy_discovery_raw,
                    )
                    if operation in _EXPLICIT_READERS:
                        params["_data_path"] = run_ctx.data_path
                    if operation == "functional_connectivity_similarity":
                        params["_run_subject"] = run_ctx.subject
                    if operation == "hb_stimulus_inference":
                        params["_atom_id"] = atom_id
                    if operation == "dot_absorption_reconstruction":
                        params["_run_identity"] = [run_ctx.subject, run_ctx.session, run_ctx.task,
                                                   run_ctx.run, run_ctx.run_id]
                    if operation in _EXPLICIT_READERS or operation in {"sensitivity_analysis", "dcm_fnirs"} or (
                        operation in RESEARCH_OPERATIONS
                    ):
                        params["_project_dir"] = host._active_project_dir
                    if operation in _REPORT_OPERATIONS:
                        params["_outdir"] = cleanup.enter_context(TemporaryDirectory(dir=run_outdir))
                    if operation in core_operations:
                        import hashlib
                        import re
                        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", atom_id)[:80]
                        suffix = hashlib.sha256(atom_id.encode()).hexdigest()[:8]
                        atom_folder = Path("atoms") / f"{safe_id}-{suffix}"
                        params["_outdir"] = str(run_outdir / atom_folder)
                        if operation in META_OPERATIONS:
                            # Binary working matrices stay local. Publish portable tables and reports.
                            params["_local_dir"] = params["_outdir"]
                            params["_outdir"] = str(outdir / "derivatives/scientific" / run_ctx.run_id / atom_folder)
                        params["_base_dir"] = str(host._active_project_dir or next(
                            (parent for parent in run_outdir.parents if (parent / "compiled").is_dir()), Path.cwd(),
                        ))
                        params["_atom_id"] = atom_id
                        params["_declared_operation"] = declared_operation
                    if (source is not None and input_key and operation in CACHE_OPERATIONS
                            and atom_backend_id == "mne_nirs"
                            and all(value is raw_input for value in params["_inputs"].values())):
                        cache = CacheStep(
                            cache_root, source, declared_operation,
                            resolve_builtin_parameters(
                                declared_operation, {k: v for k, v in params.items() if not k.startswith("_")},
                            ),
                            upstream=input_key, profile=str(worker.profile.python) if worker else "local",
                            dependency_profile=atom.get("dependency_profile_id") or "",
                            threads=host._active_blas_threads,
                        )
                    registered = declared_operation if host.registry.has(declared_operation) else operation

                    start = provenance_offset(adapter)
                    # Dispatch based on category
                    if category == "preprocessing" or (category == "validation" and operation == "compute_qc"):
                        params.setdefault("_declared_operation", declared_operation)
                        if worker:
                            result = worker.execute(registered, raw_input, params, cache)
                        else:
                            with cache.activate() if cache else nullcontext():
                                result = host._dispatch_preprocessing(adapter, raw_input, operation, params)
                        # QC emits metrics rather than a transformed data object.
                        raw_outputs[atom_id] = (
                            raw_input
                            if operation in {"compute_qc", "combat_harmonization"}
                            else result
                        )
                        if cache is not None and cache.key:
                            raw_keys[atom_id] = cache.key
                        elif operation == "compute_qc" and declared_operation != "bad_channel_detection":
                            raw_keys[atom_id] = input_key
                        intermediate_state[atom_id] = result
                        if declared_operation == "ica" and isinstance(result, dict) and "od_corrected" in result:
                            raw_outputs[atom_id] = result["od_corrected"]
                        if operation == "compute_qc" and isinstance(result, dict):
                            if declared_operation == "bad_channel_detection":
                                raw_outputs[atom_id] = result["od_clean"]
                                run_result.qc_summary[atom_id] = result["qc_report"]
                            else:
                                run_result.qc_summary[atom_id] = result
                    elif category in ("analysis", "output"):
                        params.setdefault("_declared_operation", declared_operation)
                        result = (
                            worker.execute(registered, raw_input, params) if worker
                            else host._dispatch_analysis(adapter, raw_input, operation, params)
                        )
                        intermediate_state[atom_id] = result
                        # Analysis and output atoms produce typed values
                        # (design matrices, model results, contrasts, and
                        # tables).  They must not masquerade as pass-through
                        # Raw branches.  Signal input for a join is resolved
                        # only from connected preprocessing/read atoms, with
                        # the run's loaded Raw as the legacy fallback.
                        # Store specific results for downstream injection
                        if operation == "build_design_matrix":
                            intermediate_state["design_matrix"] = result
                        elif operation == "first_level_glm":
                            intermediate_state["glm_result"] = result
                        elif operation == "estimate_contrast":
                            intermediate_state["contrast_result"] = result
                        elif operation == "channel_output":
                            intermediate_state["channel_results"] = result
                            # Preserve channel-level output for run and group reports.
                            channel_rows = host._extract_channel_list(result)
                            for row in channel_rows:
                                enriched_row = dict(row)
                                enriched_row.setdefault("source_atom_id", atom_id)
                                run_result.channel_results.append(enriched_row)
                        elif operation == "roi_output":
                            intermediate_state["roi_results"] = result
                            # Store in run_result for group summary
                            roi_rows = host._extract_roi_list(result)
                            for row in roi_rows:
                                enriched_row = dict(row)
                                enriched_row.setdefault("source_atom_id", atom_id)
                                run_result.roi_results.append(enriched_row)
                    elif spec := host.registry.get(declared_operation) or host.registry.get(operation):
                        if worker:
                            result = worker.execute(registered, raw_input, params)
                        elif spec.handler_factory_for(getattr(adapter, "backend_id", None)) is None:
                            raise ValueError(f"Operation has no registered handler: {declared_operation}")
                        else:
                            result = host.dispatcher.execute(
                                registered, OperationContext(adapter=adapter, raw=raw_input, parameters=params,
                                                             service=host),
                            )
                        intermediate_state[atom_id] = result
                    else:
                        raise ValueError(f"Unregistered operation: {declared_operation}")
                    receipt_spec = host.registry.get(declared_operation)
                    if (atom.get("template_id") or declared_operation == "connectivity_analysis") and (
                        receipt_spec and receipt_spec.execution_route in {"generic_scientific", "deep_learning"}
                        or (atom_backend_id == "cedalion" and receipt_spec
                            and receipt_spec.execution_route == "native_adapter"
                            and declared_operation not in {"snirf_reader", "optical_density", "beer_lambert_law"})
                        or declared_operation in {
                            "cv_check", "sci_check", "snr_check", "channel_distance_computation",
                            "extinction_coefficients", "peak_spectral_power", "ica",
                            "contrast", "channel_output", "roi_output", "block_average", "block_averaging",
                            "short_channel_regression", "study_design",
                        }
                    ):
                        if operation in _REPORT_OPERATIONS and isinstance(result, Path):
                            result = publish_scientific_document(result, run_ctx.run_id, outdir)
                            intermediate_state[atom_id] = result
                        lineage = {
                            "attempt_id": host._active_attempt_id,
                            "input_artifacts": [
                                {"artifact_id": record["artifact_id"], "uri": record["uri"],
                                 "sha256": record["checksum"]}
                                for producer in run_result.atom_results if producer.atom_id in predecessors
                                for record in producer.artifacts
                                if all(record.get(key) for key in ("artifact_id", "uri", "checksum"))
                            ],
                        }
                        artifact = write_scientific_result(
                            result, atom, run_outdir, outdir, declared_operation,
                            backend_id=atom_backend_id, lineage=lineage,
                        )
                        atom_result.artifacts.append(artifact)
                        run_result.artifacts.append(artifact)
                        if operation in _REPORT_OPERATIONS and isinstance(result, Path):
                            document = path_artifact_summary(
                                result, outdir, artifact_type="ScientificReport",
                                artifact_id=f"{run_ctx.run_id}-{atom_id}-{artifact['checksum']}",
                                atom_id=atom_id, step_id=declared_operation,
                            )
                            atom_result.artifacts.append(document)
                            run_result.artifacts.append(document)
                    if worker is None:
                        atom_result.provenance.update(_adapter_details(adapter, start, operation, result, params))
                    if host.atom_observer is not None:
                        host.atom_observer(operation, raw_input, params, result)
                    caught_warnings = list(caught)

                if operation in core_operations and isinstance(result, dict):
                    signal_output = result.get("signal", result.get("haemoglobin"))
                    if signal_output is not None:
                        raw_outputs[atom_id] = signal_output
                    else:
                        raw_outputs.pop(atom_id, None)
                    atom_result.provenance["backend_id"] = "core"
                    if operation in META_OPERATIONS:
                        from fnirs_flow.execution.meta_handlers import method_settings

                        atom_result.provenance["method_settings"] = method_settings(result)
                elif operation == "bids_import" and isinstance(result, dict):
                    raw_outputs[atom_id] = result["raw_data"]
                elif operation in _EXPLICIT_READERS:
                    raw_outputs[atom_id] = result
                atom_result.status = "completed"
                result_type = _value_type(result) if result is not None else "None"
                atom_result.output_handles["data"] = result_type
                if operation == "study_design":
                    atom_result.output_handles["design_spec"] = cast(dict[str, Any], result)["design_spec"]
                if isinstance(result, dict):
                    structured_warnings = result.get("warnings", [])
                    if structured_warnings is None:
                        structured_warnings = []
                    elif isinstance(structured_warnings, str):
                        structured_warnings = [structured_warnings]
                    elif not isinstance(structured_warnings, (list, tuple, set)):
                        structured_warnings = [structured_warnings]
                    warning = result.get("warning")
                    if warning:
                        structured_warnings = [*structured_warnings, warning]
                    for item in structured_warnings:
                        text = str(item)
                        if text and text not in atom_result.warnings:
                            atom_result.warnings.append(text)
                    if operation == "roi_output":
                        atom_result.output_handles["n_rois"] = int(result.get("n_rois", 0))

            except ExecutionCancelledError:
                raise
            except OSError as exc:
                atom_result.status = "failed"
                atom_result.error = str(exc)
                atom_result.error_code = "EXECUTION_IO_ERROR"
                if not continue_on_failure:
                    run_result.status = "failed"
            except (ValueError, TypeError) as exc:
                atom_result.status = "failed"
                atom_result.error = str(exc)
                if type(exc).__name__ == "GLMInputDataError":
                    atom_result.error_code = "GLM_INPUT_NONFINITE"
                    atom_result.provenance["data_quality"] = getattr(exc, "details", {})
                elif str(exc).startswith("EVENT_CONDITION_MISMATCH"):
                    atom_result.error_code = "EVENT_CONDITION_MISMATCH"
                else:
                    atom_result.error_code = "EXECUTION_VALIDATION_ERROR"
                if not continue_on_failure:
                    run_result.status = "failed"
            except TimeoutError as exc:
                atom_result.status = "failed"
                atom_result.error = str(exc)
                atom_result.error_code = "EXECUTION_TIMEOUT"
                if not continue_on_failure:
                    run_result.status = "failed"
            except Exception as exc:
                logger.exception("Unexpected error in atom %s", atom_id)
                atom_result.status = "failed"
                atom_result.error = str(exc)
                atom_result.error_code = "EXECUTION_FAILED"
                if not continue_on_failure:
                    run_result.status = "failed"

            if caught_warnings:
                seen_warning_messages = set(atom_result.warnings)
                for warning_message in caught_warnings:
                    text = f"{warning_message.category.__name__}: {warning_message.message}"
                    if text not in seen_warning_messages:
                        atom_result.warnings.append(text)
                        seen_warning_messages.add(text)

            atom_result.provenance.update(_step_provenance(cache, worker))
            if worker is not None:
                atom_result.warnings.extend(item for item in worker.warnings if item not in atom_result.warnings)
                host._append_adapter_artifacts(run_result, atom_result, worker.records[artifact_offset:], outdir)
            elif adapter is not None and hasattr(adapter, "artifacts"):
                host._append_adapter_artifacts(
                    run_result,
                    atom_result,
                    adapter.artifacts.all()[artifact_offset:],
                    outdir,
                )

            run_result.atom_results.append(atom_result)
            host._emit_progress(
                "atom_completed",
                run_id=run_ctx.run_id,
                atom_id=atom_id,
                status=atom_result.status,
                error=atom_result.error,
            )
            if atom_result.status == "failed":
                unavailable_atoms.add(atom_id)
                if not continue_on_failure:
                    return

    # Collect any residual adapter artifacts that were emitted outside an
    # atom dispatch (for example, legacy flows without an explicit read atom).
    for _, adapter_instance in adapter_pool.items():
        if hasattr(adapter_instance, "artifacts"):
            host._append_adapter_artifacts(
                run_result,
                None,
                adapter_instance.artifacts.all(),
                outdir,
            )

    if run_result.status == "running":
        run_result.status = (
            "failed" if any(result.status == "failed" for result in run_result.atom_results) else "completed"
        )


def _value_type(value: Any) -> str:
    return value.type_name if isinstance(value, WorkerValue) else type(value).__name__


def _adapter_details(adapter: Any, start: int, operation: str, result: Any, params: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = {}
    if settings := method_details(adapter, start, operation, result, params):
        details["method_settings"] = settings
    versions = getattr(adapter, "versions", None)
    if isinstance(versions, dict) and versions:
        details["backend_versions"] = versions
    return details


def _step_provenance(cache: CacheStep | None, worker: BackendWorker | None) -> dict[str, Any]:
    provenance: dict[str, Any] = {}
    if cache is not None:
        provenance["preprocessing_cache"] = cache.provenance()
    if worker is not None:
        provenance["backend_worker"] = worker.backend_id
        provenance["backend_versions"] = worker.versions
        if worker.method_settings:
            provenance["method_settings"] = worker.method_settings
    return provenance
