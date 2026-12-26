"""Project-scoped setup and diagnostics for the guided BIDS-NIRS task flow."""

from __future__ import annotations

from collections import Counter, OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fnirs_flow.application.data_use_cases import load_data_manifest
from fnirs_flow.application.errors import ProjectRevisionConflictError
from fnirs_flow.application.execution_receipts import GUIDED_SHORT_CHANNEL_ID as GUIDED_SHORT_CHANNEL_ID
from fnirs_flow.application.flow_use_cases import load_example_flow
from fnirs_flow.application.guided_writes import (
    GUIDED_WRITE_RECEIPT,
    read_guided_write_sha256,
    save_guided_write_receipt,
)
from fnirs_flow.application.models import ExecutionPreviewReceipt
from fnirs_flow.application.project_flow import get_import_metadata
from fnirs_flow.data.native import NATIVE_ROLES, native_files
from fnirs_flow.domain.project_flow import GUIDED_TASK_KEY as _GUIDE
from fnirs_flow.domain.project_flow import guided_task_metadata
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.plan_loader import resolve_runs
from fnirs_flow.execution.task_inputs import (
    TaskSignalError,
    TaskSignalStageError,
    inspect_mne_task_inputs,
    task_event_rows,
)
from fnirs_flow.flow.atoms import FlowAtom
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_THRESHOLD_M, resolve_short_channel_parameters
from fnirs_flow.flow.serialization import CURRENT_SCHEMA_VERSION, load_canonical_flow
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.transaction import ProjectTransaction
from fnirs_flow.registry.node_library import MethodAtomTemplate

_SIGNAL_EDGE = "e-mbll-glm"
GUIDED_DATASETS = {"example": "bids-nirs-tapping", "own": "project-local-data"}


class GuidedTaskStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["example", "own"]
    revision: int = Field(ge=0)


class GuidedTaskChoice(BaseModel):
    record_id: str = Field(min_length=1)
    positive: str = Field(min_length=1)
    negative: str = Field(min_length=1)
    short_channel: Literal["apply", "omit"]
    omission_reason: str = ""
    revision: int = Field(ge=0)

    @field_validator("omission_reason", mode="before")
    @classmethod
    def normalize_absent_omission_reason(cls, value: Any) -> Any:
        return "" if value is None else value


class GuidedSnapshotDesign(ExecutionPreviewReceipt):
    conditions: list[str]
    short_distance_mm: float | None


class TaskRecord(BaseModel):
    record_id: str
    subject: str
    session: str
    task: str
    run: str


class TaskDiagnostic(BaseModel):
    code: str
    message: str


class GuidedTaskStatus(BaseModel):
    active: bool
    revision: int
    guided_write_sha256: str | None = None
    mode: Literal["example", "own"] | None = None
    dataset_id: str = ""
    records: list[TaskRecord] = Field(default_factory=list)
    record_id: str = ""
    event_counts: dict[str, int] = Field(default_factory=dict)
    raw_event_counts: dict[str, int] = Field(default_factory=dict)
    excluded_conditions: dict[str, str] = Field(default_factory=dict)
    short_channels: int | None = None
    short_distance_mm: float = SHORT_CHANNEL_THRESHOLD_M * 1000
    diagnostics: list[TaskDiagnostic] = Field(default_factory=list)
    selection: GuidedTaskChoice | None = None
    next_action: str = "start"
    next_request: dict[str, Any] | None = None


class GuidedRecordPreflight(BaseModel):
    record_id: str
    event_counts: dict[str, int] = Field(default_factory=dict)
    raw_event_counts: dict[str, int] = Field(default_factory=dict)
    excluded_conditions: dict[str, str] = Field(default_factory=dict)
    short_channels: int | None = None
    short_distance_mm: float = SHORT_CHANNEL_THRESHOLD_M * 1000
    diagnostics: list[TaskDiagnostic] = Field(default_factory=list)


class GuidedBatchPreflight(BaseModel):
    project_id: str
    revision: int
    inspections: list[GuidedRecordPreflight]


class GuidedFullPreflightRead(BaseModel):
    project_id: str
    state: GuidedTaskStatus
    batch_preflight: GuidedBatchPreflight | None = None


_BINDING_REPLAY_MAX_INPUT_BYTES = 64 * 1024 * 1024
_BINDING_REPLAY_ENTRIES = 16
_binding_replay_lock = Lock()
_binding_replays: OrderedDict[tuple[ProjectStore, str, int, str, str, str], GuidedBatchPreflight] = OrderedDict()


class GuidedBindingMismatchError(ValueError):
    def __init__(self, revision: int) -> None:
        super().__init__("No saved revision matches the original bind_task_data request.")
        self.revision = revision


class GuidedTaskDataUnboundError(ValueError):
    def __init__(self, next_request: dict[str, Any]) -> None:
        super().__init__("The guided task has no bound BIDS-NIRS recordings. Bind its data before preflight.")
        self.next_request = next_request


class GuidedTaskRecordUnavailableError(ValueError):
    def __init__(self, record_id: str) -> None:
        super().__init__("The requested record ID is not available for preflight in this project.")
        self.record_id = record_id


class GuidedTaskConditionError(ValueError):
    def __init__(self, allowed_conditions: list[str]) -> None:
        super().__init__("Select two different conditions present in the event table.")
        self.allowed_conditions = allowed_conditions


def _read_flow(store: ProjectStore, project_id: str) -> FlowGraph:
    return load_canonical_flow(store.get_flow(project_id) or {})


def has_guided_task(flow: dict[str, Any] | None) -> bool:
    return guided_task_metadata(flow) is not None


def _save_flow(store: ProjectStore, project_id: str, flow: FlowGraph) -> None:
    store.update_flow(project_id, flow.model_dump(mode="json", by_alias=True, exclude_none=True))


def start_guided_task(store: ProjectStore, project_id: str, request: GuidedTaskStart) -> None:
    with ProjectTransaction(store, project_id, "guided_task_started", base_revision=request.revision) as tx:
        if get_import_metadata(store, project_id).get("read_only") or _read_flow(store, project_id).flow_atoms:
            raise ValueError("Start a new project for a guided task. Open the expert Flow to edit this project.")
        flow = load_canonical_flow(load_example_flow("demo_task_glm_real.json"))
        flow.schema_version = CURRENT_SCHEMA_VERSION
        for atom in flow.flow_atoms:
            template = MethodAtomTemplate(
                template_id=f"guided_task_glm.{atom.id}",
                name=atom.id.replace("_", " ").title(),
                category=atom.category,
                atom_type=atom.atom_type,
                operation=atom.operation,
                default_config=atom.config,
                ports=atom.ports,
                origin=atom.origin,
                evidence_refs=atom.evidence_refs,
                backend_binding=atom.backend_binding,
            )
            atom.template_id = template.template_id
            atom.template_snapshot = template.model_dump(mode="json", by_alias=True, exclude_none=True)
        flow.metadata.checklist[_GUIDE] = {"mode": request.mode, "version": 1}
        atoms = _guided_atoms(flow)
        atoms["dataset_discovery"].config["dataset_id"] = GUIDED_DATASETS[request.mode]
        if request.mode == "own":
            flow.study_design = {"type": "task"}
            design = atoms["design_matrix"].config
            design.pop("excluded_event_conditions", None)
            design["conditions"] = []
            atoms["estimate_contrast"].config["contrasts"] = []
        _save_flow(store, project_id, flow)
        save_guided_write_receipt(
            tx.output_dir, project_id, "start_guided_task", request.model_dump(), revision=request.revision + 1,
        )
        tx.commit()


def _guided_atoms(flow: FlowGraph) -> dict[str, FlowAtom]:
    atoms = flow.atom_map()
    expected = {
        "dataset_discovery": "dataset_discovery",
        "design_matrix": "build_design_matrix",
        "estimate_contrast": "estimate_contrast",
        "beer_lambert_law": "beer_lambert_law",
        "first_level_glm": "first_level_glm",
    }
    if any(
        key not in atoms or (atoms[key].operation or atoms[key].atom_type) != value
        for key, value in expected.items()
    ):
        raise ValueError("The Flow has custom analysis steps. Open the expert Flow to edit them.")
    return atoms


def resolve_guided_records(
    store: ProjectStore, project_id: str, dataset_id: str
) -> tuple[Path | None, list[RunContext]]:
    outdir = store.get_output_dir(project_id)
    compiled = outdir / "compiled"
    manifest = load_data_manifest(compiled)
    root = store.get_dataset_binding(dataset_id, project_id=project_id, legacy_fallback=False)
    if root is None or not manifest or manifest.get("dataset_id") != dataset_id:
        return None, []
    if not manifest.get("subject_session_runs"):
        return root, []
    runs = resolve_runs(compiled, ExecutionRequest(project_dir=str(outdir), data_root=str(root)))
    return root, [run for run in runs if run.relative_path.endswith("_nirs.snirf")
                  or Path(run.relative_path).suffix.lower() in NATIVE_ROLES]


def _record_input(value: str, root: Path) -> Path | None:
    if not value:
        return None
    path = Path(value).resolve()
    return path if path.is_relative_to(root) and path.is_file() else None


def guided_record_inputs(record: RunContext, root: Path) -> tuple[Path | None, Path | None]:
    return _record_input(record.data_path, root), _record_input(record.events_path, root)


def selected_guided_record(
    store: ProjectStore, project_id: str, dataset_id: str, record_id: str
) -> tuple[RunContext, Path, Path]:
    root, records = resolve_guided_records(store, project_id, dataset_id)
    selected = next((record for record in records if record.run_id == record_id), None)
    if root is None or selected is None:
        raise ValueError("Select one recording in the current project.")
    raw, events = guided_record_inputs(selected, root)
    if raw is None or events is None:
        raise ValueError("Relink the recording and its BIDS events table.")
    return selected, raw, events


def guided_input_seal(raw: Path, events: Path) -> str:
    digest = sha256()
    for path in (*native_files(raw), events):
        digest.update(str(path).encode())
        digest.update(b"\0")
        digest.update(sha256_file(path).encode())
    return digest.hexdigest()


def _inspect_record(
    state: GuidedTaskStatus | GuidedRecordPreflight, record: RunContext, root: Path, flow: FlowGraph,
) -> None:
    raw_path, events_path = guided_record_inputs(record, root)
    if raw_path is None:
        state.diagnostics.append(
            TaskDiagnostic(code="SIGNAL_MISSING", message="Relink or rediscover this recording.")
        )
        return
    if events_path is None:
        state.diagnostics.append(
            TaskDiagnostic(code="EVENTS_MISSING", message="Add the matching BIDS events.tsv and rediscover.")
        )
        return
    design = _guided_atoms(flow)["design_matrix"].config
    short_atom = flow.get_atom(GUIDED_SHORT_CHANNEL_ID)
    try:
        threshold = resolve_short_channel_parameters(short_atom.config if short_atom else {})["short_channel_threshold"]
    except ValueError as exc:
        state.diagnostics.append(TaskDiagnostic(code="SHORT_CHANNEL_CONFIG_INVALID", message=str(exc)))
        return
    state.short_distance_mm = threshold * 1000
    exclusions = flow.study_design.get("excluded_event_conditions", design.get("excluded_event_conditions")) or []
    try:
        state.raw_event_counts = raw_event_counts(events_path)
        state.excluded_conditions = {
            name: "entry_policy" for name in exclusions
            if name in state.raw_event_counts
        }
        state.event_counts, state.short_channels = inspect_mne_task_inputs(
            raw_path, events_path, excluded_conditions=exclusions, threshold=threshold
        )
    except ImportError:
        state.diagnostics.append(
            TaskDiagnostic(code="BACKEND_MISSING", message="Install the MNE-NIRS runtime to inspect data.")
        )
    except TaskSignalStageError as exc:
        state.diagnostics.append(TaskDiagnostic(code="SIGNAL_STAGE_MISMATCH", message=str(exc)))
    except TaskSignalError as exc:
        state.diagnostics.append(TaskDiagnostic(code="SIGNAL_UNREADABLE", message=f"Review the recording. {exc}"))
    except (ValueError, OSError, RuntimeError) as exc:
        state.diagnostics.append(TaskDiagnostic(code="EVENTS_INVALID", message=f"Check the BIDS event table. {exc}"))


def raw_event_counts(events_path: Path) -> dict[str, int]:
    return dict(Counter(
        condition for row in task_event_rows(str(events_path))
        if (condition := str(row.get("trial_type") or "").strip())
    ))


def guided_start_request(project_id: str, revision: int) -> dict[str, Any]:
    return {
        "action": "start_guided_task", "method": "POST", "path": f"/api/projects/{project_id}/guided-task",
        "body": {"revision": revision}, "required_fields": ["mode"],
    }


def _read_guided_task_state(
    store: ProjectStore, project_id: str,
) -> tuple[GuidedTaskStatus, FlowGraph, Path | None, list[RunContext]]:
    project = store.get(project_id)
    if project is None:
        raise KeyError(project_id)
    flow = _read_flow(store, project_id)
    settings = flow.metadata.checklist.get(_GUIDE) or {}
    mode = settings.get("mode") if isinstance(settings, dict) else None
    task_path = f"/api/projects/{project_id}/guided-task"
    if mode not in GUIDED_DATASETS or settings.get("version") != 1:
        state = GuidedTaskStatus(active=False, revision=project.revision)
        if not flow.flow_atoms and not get_import_metadata(store, project_id).get("read_only"):
            state.next_request = guided_start_request(project_id, project.revision)
        return state, flow, None, []
    _guided_atoms(flow)
    dataset_id = GUIDED_DATASETS[mode]
    root, records = resolve_guided_records(store, project_id, dataset_id)
    choice = settings.get("selection")
    state = GuidedTaskStatus(
        active=True,
        revision=project.revision,
        mode=mode,
        dataset_id=dataset_id,
        records=[
            TaskRecord(record_id=row.run_id, subject=row.subject, session=row.session, task=row.task, run=row.run)
            for row in records
        ],
        selection=GuidedTaskChoice.model_validate(choice) if choice else None,
        next_action="preflight" if records else "bind",
    )
    state.guided_write_sha256 = read_guided_write_sha256(
        store.read_output_json(project_id, GUIDED_WRITE_RECEIPT), state.revision,
    )
    if not records:
        bind_request = {
            "action": "bind_task_data", "method": "POST", "path": f"{task_path}/bind",
            "body": {"revision": project.revision},
        }
        state.next_request = bind_request
    else:
        state.next_request = {
            "action": "read_task_state",
            "method": "GET",
            "path": task_path,
            "required_fields": ["record_id"],
        }
    return state, flow, root, records


def get_guided_task(store: ProjectStore, project_id: str, record_id: str = "") -> GuidedTaskStatus:
    state, flow, root, records = _read_guided_task_state(store, project_id)
    if record_id and state.active:
        if not records and state.next_request is not None:
            raise GuidedTaskDataUnboundError(state.next_request)
        record = next((row for row in records if row.run_id == record_id), None)
        if record is None or root is None:
            raise GuidedTaskRecordUnavailableError(record_id)
        state.record_id = record_id
        _inspect_record(state, record, root, flow)
        state.next_action = "resolve_diagnostics" if state.diagnostics else "prepare"
        state.next_request = None if state.diagnostics else {
            "action": "prepare_task",
            "method": "POST",
            "path": f"/api/projects/{project_id}/guided-task/prepare",
            "body": {"record_id": record_id, "revision": state.revision},
            "required_fields": ["positive", "negative", "short_channel"],
        }
    _check_preflight_revision(store, project_id, state.revision)
    return state


def preflight_guided_records(
    store: ProjectStore, project_id: str, record_ids: list[str],
) -> GuidedBatchPreflight:
    if not record_ids or not all(record_ids) or len(set(record_ids)) != len(record_ids):
        raise ValueError("Provide distinct, nonempty record IDs for batch preflight.")
    state, flow, root, records = _read_guided_task_state(store, project_id)
    if not state.active:
        raise ValueError("Start the guided task before inspecting its records.")
    if not records and state.next_request is not None:
        raise GuidedTaskDataUnboundError(state.next_request)
    available = {record.run_id: record for record in records}
    selected = []
    for record_id in record_ids:
        if record_id not in available or root is None:
            raise GuidedTaskRecordUnavailableError(record_id)
        selected.append(available[record_id])
    assert root is not None
    return _inspect_preflight_records(store, project_id, state.revision, flow, root, selected)


def read_guided_full_preflight(
    store: ProjectStore, project_id: str, *, expected_binding: tuple[int, str] | None = None,
) -> GuidedFullPreflightRead:
    state, flow, root, records = _read_guided_task_state(store, project_id)
    if expected_binding is not None:
        base_revision, request_sha256 = expected_binding
        if state.active and state.revision == base_revision:
            _check_preflight_revision(store, project_id, state.revision)
            return GuidedFullPreflightRead(project_id=project_id, state=state)
        if not state.active or state.revision != base_revision + 1 or state.guided_write_sha256 != request_sha256:
            raise GuidedBindingMismatchError(state.revision)
    batch = None
    if state.active and root is not None and records:
        if expected_binding is None:
            batch = _inspect_preflight_records(store, project_id, state.revision, flow, root, records)
        else:
            batch = _binding_preflight_replay(
                store, project_id, state.revision, expected_binding[1], flow, root, records,
            )
    if batch is None:
        _check_preflight_revision(store, project_id, state.revision)
    return GuidedFullPreflightRead(project_id=project_id, state=state, batch_preflight=batch)


def _binding_input_seal(root: Path, records: list[RunContext]) -> str | None:
    """Hash the exact ordered inputs for small batches. Skip reuse when inputs cannot be checked."""
    try:
        inputs = []
        for record in records:
            raw, events = guided_record_inputs(record, root)
            if raw is None or events is None:
                return None
            inputs.append((raw, events))
        paths = [path for raw, events in inputs for path in (*native_files(raw), events)]
        before = [_preflight_file_state(path) for path in paths]
        if sum(size for size, *_ in before) > _BINDING_REPLAY_MAX_INPUT_BYTES:
            return None
        digest = sha256()
        for record, (raw, events) in zip(records, inputs, strict=True):
            seal = guided_input_seal(raw, events)
            digest.update(record.run_id.encode() + b"\0" + seal.encode() + b"\0")
        if inputs != [guided_record_inputs(record, root) for record in records]:
            return None
        if before != [_preflight_file_state(path) for path in paths]:
            return None
    except (OSError, RuntimeError):
        return None
    return digest.hexdigest()


def _preflight_file_state(path: Path) -> tuple[int, ...]:
    state = path.stat()
    return state.st_size, state.st_dev, state.st_ino, state.st_mtime_ns, state.st_ctime_ns


def _binding_signals_are_self_contained(root: Path, records: list[RunContext]) -> bool:
    # A file hash cannot prove the contents of data reached through external HDF5 storage.
    try:
        import h5py  # type: ignore[import-not-found, import-untyped]

        for record in records:
            raw, _ = guided_record_inputs(record, root)
            if raw is None:
                return False
            if raw.suffix.lower() in NATIVE_ROLES:
                # Do not reuse a cached preflight for multi-file native inputs.
                return False
            with h5py.File(raw, "r") as signal:
                def indirect_link(_name, info):
                    if info.type != h5py.h5l.TYPE_HARD:
                        return True
                    return None

                def external_dataset(name, info):
                    if info.type != h5py.h5o.TYPE_DATASET:
                        return None
                    dataset = h5py.h5d.open(signal.id, name)
                    properties = dataset.get_create_plist()
                    if properties.get_layout() == h5py.h5d.VIRTUAL or properties.get_external_count():
                        return True
                    return None

                if signal.id.links.visit(indirect_link, info=True) or h5py.h5o.visit(
                    signal.id, external_dataset, info=True,
                ):
                    return False
    except (ImportError, AttributeError, KeyError, OSError, RuntimeError, ValueError):
        return False
    return True


def _binding_preflight_replay(
    store: ProjectStore, project_id: str, revision: int, request_sha256: str,
    flow: FlowGraph, root: Path, records: list[RunContext],
) -> GuidedBatchPreflight:
    seal = _binding_input_seal(root, records)
    if seal is None:
        return _inspect_preflight_records(store, project_id, revision, flow, root, records)

    flow_digest = sha256(flow.model_dump_json().encode()).hexdigest()
    key = (store, project_id, revision, request_sha256, flow_digest, seal)
    with _binding_replay_lock:
        cached = _binding_replays.get(key)
        if cached is not None:
            _binding_replays.move_to_end(key)
    if cached is not None:
        _check_preflight_revision(store, project_id, revision)
        return cached.model_copy(deep=True)

    batch = _inspect_preflight_records(store, project_id, revision, flow, root, records)
    if (
        not any(row.diagnostics for row in batch.inspections)
        and _binding_signals_are_self_contained(root, records)
        and _binding_input_seal(root, records) == seal
    ):
        with _binding_replay_lock:
            _binding_replays[key] = batch.model_copy(deep=True)
            _binding_replays.move_to_end(key)
            if len(_binding_replays) > _BINDING_REPLAY_ENTRIES:
                _binding_replays.popitem(last=False)
    _check_preflight_revision(store, project_id, revision)
    return batch


def _inspect_preflight_records(
    store: ProjectStore, project_id: str, revision: int, flow: FlowGraph, root: Path, records: list[RunContext],
) -> GuidedBatchPreflight:
    inspections = []
    for record in records:
        inspection = GuidedRecordPreflight(record_id=record.run_id)
        _inspect_record(inspection, record, root, flow)
        inspections.append(inspection)
    _check_preflight_revision(store, project_id, revision)
    return GuidedBatchPreflight(project_id=project_id, revision=revision, inspections=inspections)


def _check_preflight_revision(store: ProjectStore, project_id: str, revision: int) -> None:
    current = store.get(project_id)
    if current is None:
        raise KeyError(project_id)
    if current.revision != revision:
        raise ProjectRevisionConflictError(current_revision=current.revision, requested_revision=revision)


def _configure_short_channel(flow: FlowGraph, choice: GuidedTaskChoice) -> None:
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    existing = flow.get_atom(GUIDED_SHORT_CHANNEL_ID)
    edges = flow.edge_map()
    if existing is None:
        edge = edges.get(_SIGNAL_EDGE)
        if edge is None or edge.source != "beer_lambert_law" or edge.target != "first_level_glm":
            raise ValueError("The GLM signal input was changed. Open the expert Flow to edit it.")
        if choice.short_channel == "omit":
            return
        short = create_method_atom_library().create_atom(
            "short_channel_regression", atom_id=GUIDED_SHORT_CHANNEL_ID,
            config_override={
                "short_channel_threshold": SHORT_CHANNEL_THRESHOLD_M,
                "method": "linear",
                "require_short_channels": True,
                "readiness_status": "ready",
            },
        )
        if short is None:
            raise ValueError("Short-channel regression is unavailable in this registry.")
        flow.flow_atoms.append(short)
        flow.edges = [item for item in flow.edges if item.id != _SIGNAL_EDGE]
        flow.edges.extend([
            FlowEdge(
                id="e-guided-short", source=edge.source, source_handle=edge.source_handle,
                target=GUIDED_SHORT_CHANNEL_ID, target_handle="haemoglobin",
            ),
            FlowEdge(
                id="e-guided-short-glm", source=GUIDED_SHORT_CHANNEL_ID, source_handle="haemoglobin_clean",
                target=edge.target, target_handle=edge.target_handle,
            ),
        ])
    else:
        incoming = edges.get("e-guided-short")
        outgoing = edges.get("e-guided-short-glm")
        linked = {edge.id for edge in flow.edges if GUIDED_SHORT_CHANNEL_ID in (edge.source, edge.target)}
        if (
            not incoming or not outgoing or linked != {incoming.id, outgoing.id}
            or incoming.source != "beer_lambert_law" or incoming.target != GUIDED_SHORT_CHANNEL_ID
            or outgoing.source != GUIDED_SHORT_CHANNEL_ID or outgoing.target != "first_level_glm"
            or incoming.target_handle != "haemoglobin" or outgoing.source_handle != "haemoglobin_clean"
        ):
            raise ValueError("Short-channel regression has custom connections. Edit them in the expert Flow.")
        if choice.short_channel == "apply":
            return
        flow.flow_atoms = [atom for atom in flow.flow_atoms if atom.id != GUIDED_SHORT_CHANNEL_ID]
        flow.edges = [edge for edge in flow.edges if edge.id not in linked]
        flow.edges.append(FlowEdge(
            id=_SIGNAL_EDGE, source=incoming.source, source_handle=incoming.source_handle,
            target=outgoing.target, target_handle=outgoing.target_handle,
        ))


def guided_contrast(choice: GuidedTaskChoice, conditions: list[str]) -> dict[str, Any]:
    return {
        "name": "guided_task_contrast",
        "type": "contrast",
        "conditions": conditions,
        "weights": [1 if name == choice.positive else -1 if name == choice.negative else 0 for name in conditions],
    }


def guided_snapshot_design(payload: dict[str, Any]) -> GuidedSnapshotDesign | None:
    """Describe the guided choice recorded in a historical snapshot."""
    try:
        flow = load_canonical_flow(payload)
        settings = flow.metadata.checklist.get(_GUIDE)
        if not isinstance(settings, dict) or settings.get("version") != 1:
            return None
        choice = GuidedTaskChoice.model_validate(settings.get("selection"))
        atoms = _guided_atoms(flow)
        conditions = atoms["design_matrix"].config.get("conditions")
        if (
            not isinstance(conditions, list)
            or not all(isinstance(name, str) for name in conditions)
            or not {choice.positive, choice.negative}.issubset(conditions)
            or atoms["estimate_contrast"].config.get("contrasts") != [guided_contrast(choice, conditions)]
        ):
            return None
        short = atoms.get(GUIDED_SHORT_CHANNEL_ID)
        if (short is not None) != (choice.short_channel == "apply"):
            return None
        threshold = resolve_short_channel_parameters(short.config)["short_channel_threshold"] * 1000 if short else None
    except (TypeError, ValueError):
        return None
    return GuidedSnapshotDesign(
        record_id=choice.record_id, positive=choice.positive, negative=choice.negative,
        short_channel=choice.short_channel, conditions=conditions, short_distance_mm=threshold,
    )


def configure_guided_task(store: ProjectStore, project_id: str, choice: GuidedTaskChoice) -> None:
    with ProjectTransaction(store, project_id, "guided_task_configured", base_revision=choice.revision) as tx:
        _apply_guided_task_choice(store, project_id, choice)
        tx.commit()


def _apply_guided_task_choice(store: ProjectStore, project_id: str, choice: GuidedTaskChoice) -> None:
    """Apply a guided choice in the caller's project transaction."""
    state = get_guided_task(store, project_id, choice.record_id)
    if not state.active or state.diagnostics or get_import_metadata(store, project_id).get("read_only"):
        details = " ".join(diagnostic.message for diagnostic in state.diagnostics)
        raise ValueError(details or "Open an editable guided task and select a recording.")
    conditions = list(state.event_counts)
    if choice.positive == choice.negative or {choice.positive, choice.negative} - set(conditions):
        raise GuidedTaskConditionError(conditions)
    if choice.short_channel == "apply" and not state.short_channels:
        raise ValueError("This recording has no confirmed short channels. Choose an applicable analysis.")
    if choice.short_channel == "omit" and not choice.omission_reason.strip():
        raise ValueError("Record why short-channel regression is being omitted.")
    flow = _read_flow(store, project_id)
    atoms = _guided_atoms(flow)
    atoms["design_matrix"].config["conditions"] = conditions
    contrasts = [guided_contrast(choice, conditions)]
    atoms["estimate_contrast"].config["contrasts"] = contrasts
    existing = {
        item["name"]: item
        for item in flow.study_design.get("conditions", [])
        if isinstance(item, dict) and "name" in item
    }
    flow.study_design.update(
        conditions=[existing.get(name, {"name": name}) for name in conditions],
        contrasts=contrasts,
    )
    _configure_short_channel(flow, choice)
    _, raw, events = selected_guided_record(store, project_id, state.dataset_id, choice.record_id)
    flow.metadata.checklist[_GUIDE]["selection"] = choice.model_dump()
    flow.metadata.checklist[_GUIDE]["input_seal"] = guided_input_seal(raw, events)
    flow.metadata.checklist[_GUIDE]["short_distance_mm"] = state.short_distance_mm
    _save_flow(store, project_id, flow)
