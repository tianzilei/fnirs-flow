"""Execution service and compatibility hooks for its pipeline stages."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from fnirs_flow.data.bids_events import BidsEventAudit
from fnirs_flow.execution.artifact_writer import (
    append_adapter_artifacts,
    collect_group_result_artifacts,
    path_artifact_summary,
    write_run_result_tables,
)
from fnirs_flow.execution.artifacts import ArtifactRecord, ArtifactStore
from fnirs_flow.execution.backend_worker_router import WorkerValue
from fnirs_flow.execution.dag_scheduler import resolve_edge_dependency
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.errors import ExecutionCancelledError
from fnirs_flow.execution.execution_reports import (
    register_shared_stage,
    write_dependency_provenance,
    write_execution_summary,
)
from fnirs_flow.execution.failures import FailureStore
from fnirs_flow.execution.group_executor import GroupExecutor, extract_group_config
from fnirs_flow.execution.models import AtomExecutionResult, ExecutionRequest, ExecutionResult, RunExecutionResult
from fnirs_flow.execution.operation_contracts import OperationContext, canonical_operation
from fnirs_flow.execution.operation_contracts import resolve_atom_backend_id as resolve_atom_backend_id
from fnirs_flow.execution.operation_dispatcher import OperationDispatcher
from fnirs_flow.execution.operations import OperationRegistry, create_default_registry
from fnirs_flow.execution.orchestrator import ExecutionOrchestrator
from fnirs_flow.execution.plan_loader import load_dag, load_plan, resolve_runs
from fnirs_flow.execution.provenance import ProvenanceRecord
from fnirs_flow.execution.run_dag import execute_run_dag
from fnirs_flow.execution.run_executor import RunExecutor
from fnirs_flow.execution.task_inputs import parse_task_events
from fnirs_flow.settings import Settings

logger = logging.getLogger(__name__)


class ExecutionService:
    """Execute a compiled plan through the runtime pipeline."""

    def __init__(
        self,
        registry: OperationRegistry | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        runtime_settings: Settings | None = None,
        atom_observer: Callable[[str, Any, dict[str, Any], Any], None] | None = None,
        preprocessing_cache_project: Path | None = None,
    ) -> None:
        self.registry = registry or create_default_registry()
        self.dispatcher = OperationDispatcher(self.registry)
        self.run_executor = RunExecutor(self)
        self.group_executor = GroupExecutor(self)
        self.progress_callback = progress_callback
        self.cancel_check = cancel_check
        self.atom_observer = atom_observer
        self.runtime_settings = runtime_settings or Settings.from_env()
        self.preprocessing_cache_project = preprocessing_cache_project
        self._active_blas_threads = self.runtime_settings.blas_threads or 1
        self._active_attempt_id: str = ""
        self._active_project_dir: Path | None = None

    def _check_cancelled(self) -> None:
        if self.cancel_check is not None and self.cancel_check():
            self._emit_progress("execution_cancelled")
            raise ExecutionCancelledError("Execution cancelled")

    def _emit_progress(self, event_type: str, **details: Any) -> None:
        if self.progress_callback is None:
            return
        event = {
            "type": event_type,
            "attempt_id": self._active_attempt_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **details,
        }
        try:
            self.progress_callback(event)
        except Exception:
            # Observability must never alter scientific execution semantics.
            logger.debug("Progress callback error", exc_info=True)

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        return self._execute_impl(request)

    def _execute_impl(self, request: ExecutionRequest) -> ExecutionResult:
        return ExecutionOrchestrator(self).execute(request)

    @staticmethod
    def _register_shared_stage(
        stage: RunExecutionResult, registered_ids: set[str], artifact_store: ArtifactStore,
        provenance: ProvenanceRecord, failure_store: FailureStore,
    ) -> None:
        register_shared_stage(stage, registered_ids, artifact_store, provenance, failure_store)

    @staticmethod
    def _extract_group_config(plan: dict[str, Any], dag: dict[str, Any]) -> dict[str, Any]:
        return extract_group_config(plan, dag)

    def _execute_group_scope_atoms(self, dag: dict[str, Any], outdir: Path) -> list[AtomExecutionResult]:
        """Deprecated compatibility wrapper; group ownership lives in GroupExecutor."""
        return self.group_executor.execute_atoms(dag, outdir)

    def _generate_group_summary(
        self,
        run_results: list[RunExecutionResult],
        outdir: Path,
        *,
        group_config: dict[str, Any] | None = None,
    ) -> Path | None:
        """Deprecated compatibility wrapper; group ownership lives in GroupExecutor."""
        return self.group_executor.generate_summary(run_results, outdir, group_config=group_config)

    def _load_plan(self, compiled_dir: Path) -> dict[str, Any]:
        """Load plan.json from compiled directory."""
        return load_plan(compiled_dir)

    def _load_dag(self, compiled_dir: Path) -> dict[str, Any]:
        """Load execution_dag.json from compiled directory."""
        return load_dag(compiled_dir)

    def _resolve_runs(
        self,
        compiled_dir: Path,
        request: ExecutionRequest,
    ) -> list[RunContext]:
        """Resolve data runs from manifest, filtered by request labels."""
        return resolve_runs(compiled_dir, request)

    def _execute_run(
        self,
        run_ctx: RunContext,
        plan: dict[str, Any],
        dag: dict[str, Any],
        outdir: Path,
        continue_on_failure: bool = True,
    ) -> RunExecutionResult:
        """Compatibility wrapper around the extracted single-run executor."""
        return self.run_executor.execute(
            run_ctx,
            plan,
            dag,
            outdir,
            continue_on_failure=continue_on_failure,
        )

    def _write_run_outputs(self, run_result: RunExecutionResult, outdir: Path) -> None:
        """Persist finite channel and ROI tables for one completed run."""
        write_run_result_tables(run_result, outdir)

    @staticmethod
    def _path_artifact_summary(
        path: Path,
        outdir: Path,
        *,
        artifact_type: str,
        artifact_id: str,
        atom_id: str = "",
        step_id: str = "",
    ) -> dict[str, Any]:
        """Return the stable API/UI representation of a derivative file."""
        return path_artifact_summary(
            path, outdir, artifact_type=artifact_type, artifact_id=artifact_id,
            atom_id=atom_id, step_id=step_id,
        )

    def _append_adapter_artifacts(
        self,
        run_result: RunExecutionResult,
        atom_result: AtomExecutionResult | None,
        records: list[ArtifactRecord],
        outdir: Path,
    ) -> None:
        append_adapter_artifacts(run_result, atom_result, records, outdir)

    def _collect_group_result_artifacts(self, outdir: Path) -> list[dict[str, Any]]:
        return collect_group_result_artifacts(outdir)

    def _execute_dag(
        self,
        run_ctx: RunContext,
        dag: dict[str, Any],
        outdir: Path,
        run_result: RunExecutionResult,
        continue_on_failure: bool = True,
    ) -> None:
        with ExitStack() as lifecycle:
            execute_run_dag(self, run_ctx, dag, outdir, run_result, continue_on_failure, lifecycle=lifecycle)

    def _create_backend_adapter(
        self,
        registry: Any,
        backend_id: str,
        **kwargs: Any,
    ) -> Any:
        """Create the requested backend without scientifically unsafe fallback."""
        # Resolve exception classes at call time because registry plugins/tests
        # may reload the backend module during the process lifetime.
        from fnirs_flow.adapters.backend_registry import (
            BackendLoadError,
            BackendNotAvailableError,
        )

        try:
            return registry.create(backend_id, **kwargs)
        except BackendNotAvailableError as exc:
            # Structured error for missing backend
            raise ImportError(
                f"Required backend '{backend_id}' is not available. "
                f"Please install the required package. "
                f"Error: {exc.message}"
            ) from exc
        except BackendLoadError as exc:
            # Structured error for failed backend load
            raise ImportError(
                f"Failed to load backend '{backend_id}' from '{exc.class_path}'. "
                f"Please check the installation. "
                f"Error: {exc}"
            ) from exc
        except ValueError as exc:
            # Never substitute a different scientific backend. In particular,
            # Cedalion-only MethodAtoms must not be silently executed by MNE.
            raise ImportError(f"Required backend '{backend_id}' is unavailable: {exc}") from exc

    def _inject_dependencies(
        self,
        atom: dict[str, Any],
        params: dict[str, Any],
        state: dict[str, Any],
    ) -> None:
        """Inject intermediate results from state into atom parameters.

        Uses a data-driven mapping of operation -> state keys to inject.
        """
        operation = canonical_operation(str(atom.get("operation") or atom.get("atom_type") or ""))

        # Mapping of (operation, param_key) -> state_key to auto-inject
        injection_map: dict[tuple[str, str], str] = {
            ("first_level_glm", "design_matrix"): "design_matrix",
            ("estimate_contrast", "glm_result"): "glm_result",
            ("channel_output", "contrast_result"): "contrast_result",
            ("roi_output", "channel_results"): "channel_results",
        }

        for (op, param_key), state_key in injection_map.items():
            if operation == op and param_key not in params and state_key in state:
                params[param_key] = state[state_key]

        # Special case: estimate_contrast also injects contrasts from atom config
        if operation == "estimate_contrast" and "contrasts" not in params:
            params["contrasts"] = atom.get("parameters", {}).get("contrasts", [])

        # Event-aware analyses consume the same run-level BIDS events table.
        if operation in {"build_design_matrix", "block_averaging"} and "events" not in params:
            events_path = state.get("events_path", "")
            if events_path:
                raw_obj = state.get("raw")
                # Retain the legacy event-only clock when no recording was
                # supplied. A recording must always carry its own sampling rate.
                sfreq = 10.0
                if isinstance(raw_obj, WorkerValue) and isinstance(raw_obj.preview, dict):
                    sfreq = raw_obj.preview.get("sampling_rate_hz", np.nan)
                elif raw_obj is not None:
                    sfreq = getattr(raw_obj, "info", {}).get("sfreq", np.nan)
                if isinstance(sfreq, (bool, np.bool_)) or not isinstance(sfreq, (int, float, np.floating, np.integer)):
                    raise ValueError("Expected a numeric recording sampling frequency.")
                audit: list[BidsEventAudit] | None = (
                    [] if self.atom_observer is not None and operation == "build_design_matrix" else None
                )
                events, event_id = self._parse_bids_events_tsv(
                    events_path,
                    sfreq,
                    expected_conditions=atom.get("parameters", {}).get("conditions"),
                    excluded_conditions=atom.get("parameters", {}).get("excluded_event_conditions"),
                    audit=audit,
                )
                params["events"] = events
                if operation == "build_design_matrix":
                    params["event_id"] = event_id
                    if audit is not None:
                        params["_bids_event_audit"] = audit

    def _inject_edge_dependencies(
        self,
        atom_id: str,
        atom: dict[str, Any],
        params: dict[str, Any],
        state: dict[str, Any],
        predecessors: set[str],
        atom_map: dict[str, dict[str, Any]],
    ) -> None:
        """Compatibility wrapper around the extracted pure edge resolver."""
        resolve_edge_dependency(atom_id, atom, params, state, predecessors, atom_map)

    def _dispatch_preprocessing(
        self,
        adapter: Any,
        raw: Any,
        operation: str,
        params: dict[str, Any],
    ) -> Any:
        return self.dispatcher.execute_for_adapter(
            operation, OperationContext(adapter=adapter, raw=raw, parameters=params, service=self),
            category="preprocessing",
        )

    @staticmethod
    def _public_operation_params(params: dict[str, Any], *, exclude: set[str] | None = None) -> dict[str, Any]:
        """Remove dispatch-private keys and explicit positional kwargs."""
        excluded = {"method", *(exclude or set())}
        return {key: value for key, value in params.items() if not key.startswith("_") and key not in excluded}

    def _dispatch_analysis(
        self,
        adapter: Any,
        raw: Any,
        operation: str,
        params: dict[str, Any],
    ) -> Any:
        return self.dispatcher.execute_for_adapter(
            operation, OperationContext(adapter=adapter, raw=raw, parameters=params, service=self), category="analysis",
        )

    @staticmethod
    def _normalize_hrf_model(value: Any) -> str:
        """Map common legacy UI labels to backend-supported HRF model ids."""
        model = str(value or "glover").strip().lower()
        if model in {"canonical", "canonical_hrf", "default"}:
            return "glover"
        return model

    @staticmethod
    def _normalize_contrasts(contrasts: Any, glm_result: Any) -> list[Any]:
        """Accept legacy string contrasts and convert them to adapter-ready specs."""
        if not isinstance(contrasts, list):
            raise ValueError("Expected a list of contrasts.")
        if not isinstance(glm_result, dict):
            return contrasts
        conditions = [str(item) for item in glm_result.get("conditions", [])]
        normalized: list[dict[str, Any]] = []
        for item in contrasts:
            if isinstance(item, dict):
                normalized_item = dict(item)
                if "conditions" not in normalized_item and len(normalized_item.get("weights", [])) == len(conditions):
                    normalized_item["conditions"] = conditions
                normalized.append(normalized_item)
                continue
            if not isinstance(item, str):
                raise ValueError("Expected a contrast specification or a condition label.")
            label = item.strip()
            names = [part.strip() for part in label.split(">")]
            if (len(names) > 2 or len(set(names)) != len(names)
                    or any(not name or conditions.count(name) != 1 for name in names)):
                raise ValueError(f"Unknown or ambiguous contrast conditions: {label!r}")
            # The fitted design may put nuisance regressors before the task
            # columns. Let the adapter resolve named weights in design order.
            weights = [0.0] * len(conditions)
            for name, sign in zip(names, (1.0, -1.0), strict=False):
                weights[conditions.index(name)] = sign
            normalized.append({"name": label.replace(" ", "_"), "weights": weights, "conditions": conditions})
        return normalized

    def _parse_bids_events_tsv(
        self,
        events_path: str,
        sfreq: float,
        *,
        expected_conditions: Any = None,
        excluded_conditions: Any = None,
        audit: list[BidsEventAudit] | None = None,
    ) -> tuple[np.ndarray, dict[str, int]]:
        return parse_task_events(
            events_path,
            sfreq,
            expected_conditions=expected_conditions,
            excluded_conditions=excluded_conditions,
            audit=audit,
        )

    def _write_execution_summary(
        self,
        result: ExecutionResult,
        logdir: Path,
    ) -> None:
        write_execution_summary(result, logdir)

    def _extract_roi_list(self, roi_output: Any) -> list[dict[str, Any]]:
        """Extract ROI results as a flat list from roi_output adapter result."""
        if isinstance(roi_output, dict) and "rois" in roi_output:
            result: list[dict[str, Any]] = roi_output["rois"]
            return result
        return []

    def _extract_channel_list(self, channel_output: Any) -> list[dict[str, Any]]:
        """Extract channel results as a flat list from channel_output adapter result."""
        if isinstance(channel_output, dict) and "channels" in channel_output:
            result2: list[dict[str, Any]] = channel_output["channels"]
            return result2
        return []

    def _write_dependency_provenance(
        self,
        compiled_dir: Path,
        logdir: Path,
        dag: dict[str, Any],
        run_results: list[RunExecutionResult] | None = None,
    ) -> None:
        write_dependency_provenance(compiled_dir, logdir, dag, run_results)
