"""Prepare and run one first-level recording without touching formal results."""

from __future__ import annotations

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from fnirs_flow.application.execution_use_cases import validate_project_execution
from fnirs_flow.application.guided_task import (
    _GUIDE,
    GUIDED_SHORT_CHANNEL_ID,
    _read_flow,
    get_guided_task,
    guided_contrast,
    guided_input_seal,
    selected_guided_record,
)
from fnirs_flow.application.models import (
    ArtifactSummary,
    AtomResultSummary,
    ExecuteResult,
    ExecutionJobDetail,
    RunSummary,
)
from fnirs_flow.application.project_flow import get_import_metadata
from fnirs_flow.execution.concurrency import native_thread_limit, resolve_concurrency
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.operation_contracts import canonical_operation
from fnirs_flow.execution.preview_timeline import TIMELINE_TYPE, PreviewTimelineCapture
from fnirs_flow.flow.operation_parameters import resolve_short_channel_parameters
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_store import ProjectStore

_PREVIEW_TARGETS = {"qc_metrics", "channel_output"}
_PREVIEW_OPERATIONS = {
    "dataset_discovery", "read_run", "optical_density", "compute_qc", "motion_correction",
    "filtering", "beer_lambert_law", "short_channel_regression", "build_design_matrix",
    "first_level_glm", "estimate_contrast", "channel_output",
}


class TaskPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_id: str = Field(min_length=1, pattern=r"\S")
    confirmation_id: str = Field(min_length=1, pattern=r"\S")
    idempotency_key: str = Field(min_length=1, max_length=200, pattern=r"\S")


class TaskPreviewScope(BaseModel):
    record_id: str
    revision: int
    input_seal: str
    compiled_seal: str
    positive: str
    negative: str
    short_channel: Literal["apply", "omit"]


class TaskPreviewRead(ExecutionJobDetail):
    record_id: str
    positive: str
    negative: str
    short_channel: Literal["apply", "omit"]
    artifact_urls: dict[str, str] = Field(default_factory=dict)


def _compiled_seal(compiled: Path) -> str:
    digest = sha256()
    for name in ("plan.json", "execution_dag.json", "flow.json", "data_manifest.json"):
        payload = (compiled / name).read_bytes()
        digest.update(sha256(payload).digest())
    return digest.hexdigest()


def first_level_dag(dag: dict[str, Any]) -> dict[str, Any]:
    """Keep the dependency closure for QC and first-level channel results."""
    rows = execution_atoms(dag)
    atoms = {str(atom["atom_id"]): atom for atom in rows}
    if len(atoms) != len(rows):
        raise ValueError("The preview graph has duplicate Atom IDs.")
    edges = dag.get("edges", [])
    incoming: dict[str, list[str]] = {}
    for edge in edges:
        incoming.setdefault(str(edge["target"]), []).append(str(edge["source"]))
    required: set[str] = set()
    pending = list(_PREVIEW_TARGETS)
    while pending:
        atom_id = pending.pop()
        if atom_id in required:
            continue
        atom = atoms.get(atom_id)
        if atom is None or atom.get("execution_scope", "run") != "run":
            raise ValueError("The first-level preview needs a missing or non-recording dependency.")
        if canonical_operation(str(atom.get("operation", ""))) not in _PREVIEW_OPERATIONS:
            raise ValueError("This Flow uses a custom dependency. Run it in the expert workspace.")
        if atom.get("backend_id") not in (None, "", "mne_nirs", "core"):
            raise ValueError("This guided preview supports only the MNE-NIRS environment.")
        required.add(atom_id)
        pending.extend(incoming.get(atom_id, []))
    if not {"read_run", "design_matrix", "first_level_glm", "estimate_contrast"}.issubset(required):
        raise ValueError("The Flow no longer has the guided first-level analysis path.")
    return {
        "atoms": [atom for key, atom in atoms.items() if key in required],
        "edges": [edge for edge in edges if edge["source"] in required and edge["target"] in required],
        "execution_layers": [[key for key in layer if key in required] for layer in dag["execution_layers"]],
    }


def prepare_task_preview(store: ProjectStore, project_id: str, record_id: str) -> TaskPreviewScope:
    if get_import_metadata(store, project_id).get("read_only"):
        raise ValueError("Open an editable project to run a preview.")
    state = get_guided_task(store, project_id, record_id)
    choice = state.selection
    if not state.active or not choice or choice.record_id != record_id:
        raise ValueError("Save and check the choices for this recording first.")
    if state.diagnostics:
        raise ValueError(" ".join(item.message for item in state.diagnostics))
    flow = _read_flow(store, project_id)
    design = flow.get_atom("design_matrix")
    contrast = flow.get_atom("estimate_contrast")
    assert design is not None and contrast is not None  # Checked by get_guided_task.
    conditions = list(state.event_counts)
    if (
        not {choice.positive, choice.negative}.issubset(conditions)
        or design.config.get("conditions") != conditions
        or contrast.config.get("contrasts") != [guided_contrast(choice, conditions)]
    ):
        raise ValueError("The event conditions or contrast changed. Save and check the choices again.")
    short = flow.get_atom(GUIDED_SHORT_CHANNEL_ID)
    short_params = resolve_short_channel_parameters(short.config) if short else None
    if choice.short_channel == "apply":
        if (
            not short_params or not state.short_channels or not short_params["require_short_channels"]
            or flow.metadata.checklist[_GUIDE].get("short_distance_mm") != state.short_distance_mm
        ):
            raise ValueError("Short-channel regression is no longer applicable. Check the method choice again.")
    elif short is not None:
        raise ValueError("The saved Flow differs from the short-channel choice. Check the choices again.")
    _, raw, events = selected_guided_record(store, project_id, state.dataset_id, record_id)
    input_seal = guided_input_seal(raw, events)
    if input_seal != flow.metadata.checklist[_GUIDE].get("input_seal"):
        raise ValueError("The bound recording or event table changed. Save and check the choices again.")
    compiled = store.get_output_dir(project_id) / "compiled"
    # Diagnose the saved choices before the general compiler digest check.
    try:
        dag = first_level_dag(json.loads((compiled / "execution_dag.json").read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise ValueError("Validate and compile the saved task before starting a preview.") from exc
    atoms = {atom["atom_id"]: atom for atom in execution_atoms(dag)}
    if (atoms["design_matrix"]["parameters"].get("conditions") != conditions
            or atoms["estimate_contrast"]["parameters"].get("contrasts") != [guided_contrast(choice, conditions)]):
        raise ValueError("The compiled conditions or contrast differ from the saved guided choices. Prepare again.")
    short_atoms = [
        atom["atom_id"] for atom in atoms.values()
        if canonical_operation(str(atom.get("operation"))) == "short_channel_regression"
    ]
    if short_atoms != ([GUIDED_SHORT_CHANNEL_ID] if choice.short_channel == "apply" else []):
        raise ValueError("The preview path differs from the confirmed short-channel choice.")
    if short_params is not None and atoms[GUIDED_SHORT_CHANNEL_ID]["parameters"] != short_params:
        raise ValueError("Compiled short-channel regression differs from the saved choice. Prepare again.")
    if not validate_project_execution(store, project_id):
        raise ValueError("Validate and compile the saved task before starting a preview.")
    return TaskPreviewScope(
        record_id=record_id, revision=state.revision, input_seal=input_seal, compiled_seal=_compiled_seal(compiled),
        positive=choice.positive, negative=choice.negative, short_channel=choice.short_channel,
    )


def execute_task_preview(
    store: ProjectStore,
    project_id: str,
    scope: TaskPreviewScope,
    attempt_id: str,
    outdir: Path,
    cancel_check: Callable[[], bool],
    confirmation_id: str = "",
) -> ExecuteResult:
    from fnirs_flow.execution.errors import ExecutionCancelledError
    from fnirs_flow.execution.service import ExecutionService

    timeline = PreviewTimelineCapture()
    with TemporaryDirectory(prefix="fnirs-preview-input-") as temp:
        # Freeze the inputs under the project lock without redirecting any
        # formal readers/writers to a preview staging directory.
        registry = get_lock_registry(lock_dir=store.lock_dir)
        holder, cross_lock = registry.acquire_write(project_id, operation="prepare_guided_preview")
        try:
            with store.locked():
                if cancel_check():
                    raise ExecutionCancelledError("Preview cancelled")
                if confirmation_id:
                    from fnirs_flow.application.task_confirmation import check_confirmation

                    check_confirmation(store, project_id, confirmation_id)
                    scope = prepare_task_preview(store, project_id, scope.record_id)
                elif store.read_current_revision(project_id) != scope.revision:
                    raise ValueError("The project changed while waiting. Check the task and run it again.")
                current = prepare_task_preview(store, project_id, scope.record_id)
                if current != scope:
                    raise ValueError("The saved Flow or data changed while waiting. Check the task and try again.")
                state = get_guided_task(store, project_id)
                record, raw, events = selected_guided_record(store, project_id, state.dataset_id, scope.record_id)
                compiled = store.get_output_dir(project_id) / "compiled"
                dag = first_level_dag(json.loads((compiled / "execution_dag.json").read_text(encoding="utf-8")))
                from fnirs_flow.data.native import native_files

                frozen_raw = Path(temp) / raw.name
                frozen_events = Path(temp) / events.name
                sources = native_files(raw)
                copies = [(source, Path(temp) / source.relative_to(raw.parent)) for source in sources]
                if events not in sources:
                    copies.append((events, frozen_events))
                for source, target in copies:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    copyfile(source, target)
                if (
                    guided_input_seal(raw, events) != scope.input_seal
                    or any(sha256_file(target) != sha256_file(source) for source, target in copies)
                ):
                    raise ValueError("The recording changed while preparing the preview. Check and try again.")
        finally:
            registry.release_write(project_id, holder, cross_lock)
        frozen = record.model_copy(update={"data_path": str(frozen_raw), "events_path": str(frozen_events)})
        service = ExecutionService(cancel_check=cancel_check, atom_observer=timeline.observe)
        concurrency = resolve_concurrency(service.runtime_settings, run_count=1)
        with native_thread_limit(concurrency.blas_threads):
            result = service.run_executor.execute(frozen, {}, dag, outdir, continue_on_failure=False)

    if cancel_check():
        raise ExecutionCancelledError("Preview cancelled")
    if result.run_id != scope.record_id:
        raise ValueError("The preview returned a different recording.")
    _, current_raw, current_events = selected_guided_record(store, project_id, state.dataset_id, scope.record_id)
    if guided_input_seal(current_raw, current_events) != scope.input_seal:
        raise ValueError("The data changed during the preview. Check the task and run it again.")

    def artifact_summary(artifact: dict[str, Any]) -> ArtifactSummary:
        relative = str(artifact.get("relative_path", ""))
        return ArtifactSummary.model_validate({**artifact, "path": relative, "uri": "", "resolved_path": ""})

    artifacts = [artifact_summary(artifact) for artifact in result.artifacts]
    if result.status == "completed":
        artifact = timeline.publish(
            outdir, record_id=scope.record_id, revision=scope.revision,
            input_seal=scope.input_seal, compiled_seal=scope.compiled_seal,
        )
        artifacts.append(ArtifactSummary(
            artifact_id="preview-timeline", type=TIMELINE_TYPE, path=artifact.name,
            relative_path=artifact.name, checksum=sha256_file(artifact), exists=True,
        ))

    run = RunSummary(
        run_id=result.run_id, status=result.status, subject=record.subject, session=record.session, run=record.run,
        started_at=result.started_at, completed_at=result.completed_at,
        artifacts=artifacts,
        atom_results=[
            AtomResultSummary(
                atom_id=atom.atom_id, status=atom.status,
                output_handles={
                    **atom.output_handles,
                    **{
                        key: result.qc_summary[atom.atom_id][key]
                        for key in ("n_channels", "n_bad_channels")
                        if key in result.qc_summary.get(atom.atom_id, {})
                    },
                },
                warnings=atom.warnings, error=atom.error,
                artifacts=[artifact_summary(artifact) for artifact in atom.artifacts],
            )
            for atom in result.atom_results
        ],
    )
    return ExecuteResult(
        attempt_id=attempt_id, total_runs=1, successful=int(result.status == "completed"),
        failed=int(result.status != "completed"), runs=[run],
        failure_ids=[] if result.status == "completed" else [result.run_id],
    )
