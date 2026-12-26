"""Inspect and confirm the effective guided Task GLM analysis and its input files."""

from __future__ import annotations

import json
import platform
import shutil
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from fnirs_flow.application.data_use_cases import load_data_manifest
from fnirs_flow.application.errors import ProjectRevisionConflictError
from fnirs_flow.application.execution_use_cases import validate_project_execution
from fnirs_flow.application.flow_use_cases import compile_project_flow_to_staging, validate_project_flow
from fnirs_flow.application.guided_contract import has_operator_signoff
from fnirs_flow.application.guided_task import (
    _GUIDE,
    GuidedTaskChoice,
    GuidedTaskDataUnboundError,
    GuidedTaskStatus,
    _apply_guided_task_choice,
    _read_flow,
    get_guided_task,
    guided_record_inputs,
    raw_event_counts,
    resolve_guided_records,
)
from fnirs_flow.application.guided_writes import save_guided_write_receipt
from fnirs_flow.application.models import OperatorSignature
from fnirs_flow.application.task_preview import prepare_task_preview
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.task_inputs import inspect_mne_task_inputs
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction
from fnirs_flow.infrastructure.uri import ProjectURI

_CONFIRMATION = Path("guided_task/confirmation.json")
_ROOT_INPUTS = {"dataset_description.json", "participants.json", "participants.tsv"}


class TaskConfirmationError(ValueError):
    pass


class TaskPlanNotPreparedError(TaskConfirmationError):
    def __init__(self, revision: int, next_request: dict[str, Any]) -> None:
        super().__init__("Bind the data and prepare the model before confirming it.")
        self.revision = revision
        self.next_request = next_request


class TaskPreparationMismatchError(TaskConfirmationError):
    def __init__(self, revision: int) -> None:
        super().__init__("No saved revision matches the original prepare_task request.")
        self.revision = revision


class TaskPlanScope(BaseModel):
    plan_id: str
    preview_record_id: str
    formal_record_ids: list[str]
    mode: str
    dataset_id: str
    data_sha256: str
    bindings_sha256: str
    execution_plan_sha256: str


class TaskPlanReview(TaskPlanScope):
    revision: int
    conditions: list[str]
    contrasts: list[dict[str, Any]]
    records: dict[str, dict[str, Any]]
    short_channel: str
    short_distance_mm: float
    omission_reason: str
    effective_parameters: dict[str, dict[str, Any]]
    environment: dict[str, str]


class TaskPlan(TaskPlanReview):
    input_files: dict[str, str]


class TaskApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(min_length=1)
    approved_by: OperatorSignature
    preview_record_id: str = Field(min_length=1)
    formal_record_ids: list[str] = Field(min_length=1)


class TaskConfirmationSummary(BaseModel):
    confirmation_id: str
    project_id: str
    approved_by: str
    approved_at: str
    approval_method: Literal["operator_signature"] | None = None
    plan: TaskPlanScope


class TaskConfirmation(TaskConfirmationSummary):
    plan: TaskPlan
    # Kept for existing token-verified receipts. A typed name makes no identity claim.
    operator_verified: bool = False

    def has_signoff(self) -> bool:
        return has_operator_signoff(self.model_dump(exclude={"plan"}))


def _digest(payload: Any) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _environment() -> dict[str, str]:
    result = {"python": platform.python_version(), "platform": f"{platform.system()}-{platform.machine()}"}
    for package in ("mne", "mne-nirs", "mne-bids", "numpy", "scipy", "fnirs-flow"):
        try:
            result[package] = version(package)
        except PackageNotFoundError:
            result[package] = "unavailable"
    return result


def _inputs(
    root: Path, required: set[Path], recording_dirs: set[Path], manifest: dict[str, Any],
) -> dict[str, str]:
    files = set(required)
    files.update(root / name for name in _ROOT_INPUTS if (root / name).is_file())
    for entry in manifest.get("files", []):
        relative = ProjectURI(entry["uri"]).path if entry.get("uri") else Path(entry["path"])
        path = root / relative
        if path.parent in recording_dirs and not path.name.startswith("."):
            files.add(path)
    for entry in manifest.get("metadata_tables", []):
        files.add(root / ProjectURI(entry["uri"]).path if entry.get("uri") else root / entry["path"])
    result = {}
    for path in sorted(files):
        if ".." in path.parts or not path.resolve().is_relative_to(root) or not path.is_file():
            raise TaskConfirmationError("A required input is missing or outside the bound BIDS folder.")
        result[path.relative_to(root).as_posix()] = sha256_file(path)
    return result


def _read_plan(
    store: ProjectStore, project_id: str, *, state: GuidedTaskStatus | None = None,
) -> tuple[TaskPlan, Path]:
    if state is None:
        state = get_guided_task(store, project_id)
    if state.next_action == "bind" and state.next_request is not None:
        raise GuidedTaskDataUnboundError(state.next_request)
    choice = state.selection
    if state.next_action == "preflight" and choice is None and state.next_request is not None:
        raise TaskPlanNotPreparedError(state.revision, state.next_request)
    if not state.active or choice is None or not state.records:
        raise TaskConfirmationError("Bind the data and prepare the model before confirming it.")
    preview = prepare_task_preview(store, project_id, choice.record_id)
    root, records = resolve_guided_records(store, project_id, state.dataset_id)
    if root is None or not records:
        raise TaskConfirmationError("Relink the guided task inputs before preparing the plan.")
    flow = _read_flow(store, project_id)
    compiled = store.get_output_dir(project_id) / "compiled"
    dag = json.loads((compiled / "execution_dag.json").read_text(encoding="utf-8"))
    parameters = {atom["atom_id"]: atom["parameters"] for atom in execution_atoms(dag)}
    design = parameters["design_matrix"]
    conditions = list(design["conditions"])
    exclusions = design.get("excluded_event_conditions") or []
    threshold = parameters.get("guided_short_channel", {}).get(
        "short_channel_threshold", flow.metadata.checklist[_GUIDE]["short_distance_mm"] / 1000,
    )
    from fnirs_flow.data.native import native_files

    required: set[Path] = set()
    recording_dirs: set[Path] = set()
    summaries = {}
    for record in records:
        raw, events = guided_record_inputs(record, root)
        if raw is None or events is None:
            raise TaskConfirmationError(f"Relink the raw recording and events table for {record.run_id}.")
        required.update((*native_files(raw), events))
        recording_dirs.add(raw.parent)
        counts, short = inspect_mne_task_inputs(
            raw, events, excluded_conditions=exclusions,
            threshold=threshold,
        )
        if set(counts) != set(conditions) or (choice.short_channel == "apply" and not short):
            raise TaskConfirmationError(f"Effective conditions or short channels do not support {record.run_id}.")
        raw_counts = raw_event_counts(events)
        summaries[record.run_id] = {
            "recording_path": raw.relative_to(root).as_posix(),
            "events_path": events.relative_to(root).as_posix(),
            "raw_event_counts": raw_counts,
            "event_counts": counts,
            "excluded_conditions": {name: "entry_policy" for name in exclusions if name in raw_counts},
            "short_channels": short,
        }
    manifest = load_data_manifest(compiled) or {}
    if len(manifest.get("subject_session_runs", [])) != len(records):
        raise TaskConfirmationError("The compiled batch includes recordings outside the guided plan.")
    inputs = _inputs(root, required, recording_dirs, manifest)
    data_manifest = "".join(f"{digest}  {name}\n" for name, digest in sorted(inputs.items()))
    plan = json.loads((compiled / "plan.json").read_text(encoding="utf-8"))
    # Layout and labels belong to the editable Flow, while execution choices
    # belong to the compiled DAG and the scientific sections of the plan.
    descriptive = {"description", "reference", "tags", "evidence_refs", "template_snapshot", "parameter_sources"}
    dag["atoms"] = [{k: v for k, v in atom.items() if k not in descriptive} for atom in dag["atoms"]]
    scientific = {
        k: plan.get(k) for k in (
            "study_design", "data_semantics", "solver", "acquisition", "conditions", "contrasts", "roi_definitions",
            "execution", "exports",
        )
    }
    derived_inputs = {
        pattern: sha256_file(compiled / pattern)
        for pattern in (
            "participant_table_manifest.json", "participant_table.snapshot", "column_role_map.json",
            "participant_exclusion_manifest.csv",
        )
        if (compiled / pattern).is_file()
    }
    identity = dict(
        preview_record_id=preview.record_id, formal_record_ids=[record.run_id for record in records],
        mode=state.mode, dataset_id=state.dataset_id, data_sha256=sha256(data_manifest.encode()).hexdigest(),
        bindings_sha256=sha256(str(root).encode()).hexdigest(), input_files=inputs,
        conditions=conditions, contrasts=parameters["estimate_contrast"]["contrasts"],
        records=summaries, short_channel=choice.short_channel, omission_reason=choice.omission_reason,
        short_distance_mm=threshold * 1000,
        execution_plan_sha256=_digest([dag, scientific, derived_inputs]),
        effective_parameters=parameters,
        environment=_environment(),
    )
    return TaskPlan(plan_id=_digest([project_id, identity]), revision=state.revision, **identity), root


def read_task_plan(store: ProjectStore, project_id: str) -> TaskPlan:
    return _read_plan(store, project_id)[0]


def read_prepared_task(
    store: ProjectStore, project_id: str, base_revision: int, request_sha256: str,
) -> TaskPlan | None:
    """Read only the exact plan committed by the interrupted preparation."""
    state = get_guided_task(store, project_id)
    if state.active and state.revision == base_revision:
        return None
    if not state.active or state.revision != base_revision + 1 or state.guided_write_sha256 != request_sha256:
        raise TaskPreparationMismatchError(state.revision)
    plan, _ = _read_plan(store, project_id, state=state)
    current = store.get(project_id)
    if current is None:
        raise KeyError(project_id)
    if current.revision != state.revision:
        raise ProjectRevisionConflictError(current.revision, state.revision)
    return plan


def prepare_guided_task(store: ProjectStore, project_id: str, choice: GuidedTaskChoice) -> TaskPlan:
    with ProjectTransaction(store, project_id, reason="guided_task_prepared", base_revision=choice.revision) as tx:
        _apply_guided_task_choice(store, project_id, choice)
        validated = validate_project_flow(store, project_id)
        if not validated.is_valid:
            raise ValueError("; ".join(validated.errors) or "Resolve Flow validation errors before preparing the task.")
        compile_project_flow_to_staging(store, project_id, tx.output_dir)
        plan = read_task_plan(store, project_id)
        save_guided_write_receipt(
            tx.output_dir, project_id, "prepare_task", choice.model_dump(), revision=choice.revision + 1,
        )
        revision = int(tx.commit()["revision"])
    return plan.model_copy(update={"revision": revision})


def get_confirmation(store: ProjectStore, project_id: str) -> TaskConfirmation | None:
    payload = store.read_output_json(project_id, _CONFIRMATION)
    return TaskConfirmation.model_validate(payload) if payload is not None else None


def confirm_task(store: ProjectStore, project_id: str, request: TaskApprovalRequest) -> TaskConfirmation:
    confirmation, _ = confirm_task_with_revision(store, project_id, request)
    return confirmation


def confirm_task_with_revision(
    store: ProjectStore, project_id: str, request: TaskApprovalRequest,
) -> tuple[TaskConfirmation, int]:
    with ProjectTransaction(store, project_id, reason="confirm_guided_task") as tx:
        plan = read_task_plan(store, project_id)
        if (request.plan_id != plan.plan_id or request.preview_record_id != plan.preview_record_id
                or sorted(request.formal_record_ids) != sorted(plan.formal_record_ids)):
            raise TaskConfirmationError("The model or execution scope changed. Read the plan and confirm again.")
        if not request.approved_by.strip():
            raise ValueError("Enter an operator signature.")
        saved = get_confirmation(store, project_id)
        if (saved and saved.has_signoff() and saved.plan.plan_id == plan.plan_id
                and saved.approved_by == request.approved_by.strip()):
            return saved, plan.revision
        now = datetime.now(timezone.utc).isoformat()
        confirmation = TaskConfirmation(
            confirmation_id=_digest([plan.plan_id, now]), project_id=project_id,
            approved_by=request.approved_by.strip(), approved_at=now, plan=plan, approval_method="operator_signature",
        )
        target = tx.output_dir / _CONFIRMATION
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(confirmation.model_dump_json(indent=2), encoding="utf-8")
        revision = int(tx.commit()["revision"])
        return confirmation, revision


def check_confirmation(
    store: ProjectStore, project_id: str, confirmation_id: str,
) -> tuple[TaskConfirmation, TaskPlan, Path]:
    confirmation = get_confirmation(store, project_id)
    if (confirmation is None or confirmation.project_id != project_id
            or confirmation.confirmation_id != confirmation_id):
        raise TaskConfirmationError("Read the current task plan and supply its confirmation.")
    if not confirmation.has_signoff():
        raise TaskConfirmationError("Sign the current task plan again.")
    try:
        plan, root = _read_plan(store, project_id)
    except (ValueError, OSError) as exc:
        raise TaskConfirmationError(f"The task inputs changed. Prepare and confirm the task again. {exc}") from exc
    if confirmation.plan.plan_id != plan.plan_id:
        raise TaskConfirmationError("The effective model, inputs, or scope changed. Prepare and confirm again.")
    if not validate_project_execution(store, project_id):
        raise TaskConfirmationError("Prepare the compiled task before running.")
    return confirmation, plan, root


def copy_confirmed_inputs(plan: TaskPlan, root: Path, staging: Path) -> None:
    """Use the exact approved files even if the original data changes during execution."""
    for relative, expected in plan.input_files.items():
        source = (root / relative).resolve()
        if not source.is_relative_to(root) or not source.is_file():
            raise TaskConfirmationError("The original data moved before execution.")
        target = staging / relative
        if (Path(relative).is_absolute() or ".." in Path(relative).parts
                or not target.resolve().is_relative_to(staging.resolve()) or target.exists()):
            raise TaskConfirmationError("The approved input has an invalid or repeated staging path.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as reader, target.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        if sha256_file(target) != expected:
            raise TaskConfirmationError("The input changed while preparing the approved run. Confirm again.")
