"""Application request/result contracts shared by interface adapters."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

from fnirs_flow.ai.parameter_contract import MAX_CONFIRMATION_ITEM_LENGTH, MAX_CONFIRMATION_ITEMS
from fnirs_flow.domain.ai_models import AIAcceptedAdvice, AIAdviceProvenance
from fnirs_flow.domain.ai_models import AIModelConfiguration as AIModelConfiguration
from fnirs_flow.domain.ai_models import AIProviderCatalog as AIProviderCatalog
from fnirs_flow.domain.ai_models import AIProviderConfiguration as AIProviderConfiguration
from fnirs_flow.domain.project_models import ProjectRead as ProjectRead
from fnirs_flow.domain.project_models import ProjectSnapshot as ProjectSnapshot
from fnirs_flow.exporters.package_policy import EXPORT_PROFILE
from fnirs_flow.validation.models import ReadinessResult


class ProjectCreate(BaseModel):
    name: str = Field(
        ...,
        min_length=1,
        max_length=256,
        pattern=r"^[a-zA-Z0-9_\- ]+$",
    )
    description: str = Field(default="", max_length=1024)
    data_root: str = Field(default="", max_length=4096)


class ProjectStatus(BaseModel):
    """Authoritative, reload-safe project readiness state."""

    flow_saved: bool = False
    validated: bool = False
    compiled: bool = False
    data_discovered: bool = False
    runnable_runs: int = 0
    executed: bool = False
    flow_revision: int = 0
    compiled_revision: int = 0
    last_attempt_id: str = ""
    last_execution_status: str = ""
    read_only: bool = False
    quarantined_atoms: list[str] = Field(default_factory=list)


class FlowUpdate(BaseModel):
    flow: dict[str, Any] = Field(..., description="Complete flow dict")
    debounce: bool = Field(False, description="Legacy hint; conditional HTTP saves always persist atomically")
    update_validation: bool = Field(False, description="Record validation for the Flow in the same save")

    @field_validator("flow")
    @classmethod
    def validate_flow_size(cls, v: dict[str, Any]) -> dict[str, Any]:
        import json

        size = len(json.dumps(v, allow_nan=False).encode())
        if size > 1_000_000:  # 1MB limit for flow dict
            raise ValueError(f"Flow dict too large ({size} bytes, max 1MB)")
        return v


class ValidationResult(BaseModel):
    is_valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    risks: list[dict[str, Any]] = Field(default_factory=list)


class SavedFlowValidation(BaseModel):
    flow_version: str
    result: ValidationResult | None


class FlowWriteResult(BaseModel):
    status: str
    flow_version: str
    validation: ValidationResult | None = None


class CompileResult(BaseModel):
    flow_id: str
    revision: int = 0
    steps: int
    layers: int
    output_files: list[str] = Field(default_factory=list)
    dag_layers: list[list[dict[str, str]]] = Field(default_factory=list)
    # MethodAtom-first: atom count and atom types
    atoms: int = 0
    atom_types: list[str] = Field(default_factory=list)


class BackendDescription(BaseModel):
    backend_id: str
    class_path: str
    dependency_profile_id: str | None = None
    display_name: str
    description: str = ""
    is_available: bool
    is_loaded: bool


class DatasetRead(BaseModel):
    dataset_id: str
    name: str
    source_kind: str
    url: str = ""
    doi: str = ""
    citation: str = ""
    license: str = ""
    description: str = ""
    folder_name: str = ""


class DryRunResult(BaseModel):
    total_runs: int
    planned_runs: list[dict[str, Any]] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)


class DiscoverResult(BaseModel):
    dataset_id: str
    files: int
    runs: int
    local_root: str
    dataset_path: str | None = None
    source_url: str = ""
    metadata_tables: int = 0
    participant_table_paths: list[str] = Field(default_factory=list)
    processed_hb: dict[str, Any] = Field(default_factory=dict)


class ParticipantTableImportRequest(BaseModel):
    path: str
    table_kind: str = Field(default="participant", pattern="^(participant|observation)$")
    id_column: str = "participant_id"
    include_column: str = "include"
    group_column: str = "group"
    label_column: str = ""
    site_column: str = "site"
    scanner_column: str = "scanner_id"
    covariate_columns: list[str] = Field(default_factory=list)
    session_column: str = "session"
    timepoint_column: str = "timepoint"
    pair_id_column: str = "pair_id"
    dyad_id_column: str = "dyad_id"
    participant_role_column: str = "participant_role"
    delimiter: str = "auto"
    encoding: str = "utf-8-sig"
    ai_assistance: AIAcceptedAdvice | None = None


class ParticipantTableImportResult(BaseModel):
    table_kind: str
    rows: int
    table_path: str = ""
    preview_only: bool = False
    columns: list[dict[str, Any]] = Field(default_factory=list)
    manifest: dict[str, Any] = Field(default_factory=dict)
    column_role_map: dict[str, Any] = Field(default_factory=dict)
    validation_report: dict[str, Any] = Field(default_factory=dict)
    preview_rows: list[dict[str, Any]] = Field(default_factory=list)


class DataWorkspaceState(BaseModel):
    discovery: DiscoverResult | None = None
    participant_table: ParticipantTableImportResult | None = None


class RunExportRecordingEvidence(BaseModel):
    record_id: str
    short_channel_status: str | None


class RunExportMethodEvidence(BaseModel):
    confirmation_id: str | None = None
    execution_plan_sha256: str | None = None
    recordings: list[RunExportRecordingEvidence] | None = None


class RunExportEvidence(BaseModel):
    include_history: bool
    result_table_count: int
    result_tables_sha256: dict[str, str] | None = None
    method_evidence: RunExportMethodEvidence | None = None


class ExportResult(BaseModel):
    package_path: str
    size_bytes: int
    download_url: str | None = None
    profile: str = EXPORT_PROFILE
    project_id: str | None = None
    run_id: str | None = None
    snapshot_id: str | None = None
    verified: bool | None = None
    run_evidence: RunExportEvidence | None = None
    contents: list[str] = Field(default_factory=list)
    submission_lookup: str | None = None


class RunExportLookup(ExportResult):
    project_id: str
    run_id: str
    snapshot_id: str
    verified: Literal[True]


class ExportRequest(BaseModel):
    profile: str = Field(
        default=EXPORT_PROFILE, json_schema_extra={"deprecated": True},
        description="Omit this field. Legacy profile names also produce the full reproducibility package.",
    )
    snapshot_id: str | None = None
    attempt_id: str | None = None
    run_id: str | None = None
    include_history: bool = False


OperatorSignature = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"\S"),
]


class RunArchiveRequest(BaseModel, extra="forbid"):
    archived_by: OperatorSignature


class RunArchiveResult(BaseModel):
    run_id: str
    snapshot_id: str
    archive_sha256: str
    archive_path: str
    archived_by: str | None = None
    archived_at: str | None = None


class ExportPreviewRequest(BaseModel, extra="forbid"):
    run_id: str | None = Field(default=None, min_length=1, max_length=200)


class ExportConfirmation(ExportPreviewRequest):
    review_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    archived_by: OperatorSignature | None = None


class ExportPreview(BaseModel):
    project_id: str
    snapshot_id: str
    run_id: str | None = None
    review_id: str
    contents: list[str]
    archive_action: Literal["none", "archive", "already_archived"]


class ConfirmedExportResult(ExportResult):
    archive: RunArchiveResult | None = None
    archive_error: str | None = None


class ArtifactSummary(BaseModel):
    artifact_id: str = ""
    type: str
    uri: str = ""
    path: str = ""
    resolved_path: str = ""
    relative_path: str = ""
    checksum: str = ""
    exists: bool = False
    atom_id: str = ""
    step_id: str = ""


class AtomResultSummary(BaseModel):
    atom_id: str
    status: str
    output_handles: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[ArtifactSummary] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None


class RunSummary(BaseModel):
    run_id: str
    status: str
    subject: str = ""
    session: str = ""
    run: str = ""
    started_at: str = ""
    completed_at: str = ""
    atom_results: list[AtomResultSummary] = Field(default_factory=list)
    artifacts: list[ArtifactSummary] = Field(default_factory=list)


class ExecuteResult(BaseModel):
    attempt_id: str = ""
    snapshot_id: str = ""
    commit_id: str = ""
    run_archive_sha256: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    archived_by: str | None = None
    archived_at: str | None = None
    total_runs: int = Field(strict=True)
    successful: int = Field(strict=True)
    failed: int = Field(strict=True)
    runs: list[RunSummary] = Field(default_factory=list)
    failure_ids: list[str] = Field(default_factory=list)


class _ExecutionJobState(BaseModel):
    attempt_id: str
    project_id: str
    commit_id: str = ""
    snapshot_id: str = ""
    confirmation_id: str = ""
    submission_digest: str = ""
    submission_scope: str = ""
    status: str
    status_url: str = ""
    created_at: str
    started_at: str = ""
    completed_at: str = ""
    recovery_count: int = 0
    cancel_requested: bool = False
    error: str | None = None
    error_code: str | None = None


class ExecutionJobRead(_ExecutionJobState):
    """Persistent state for one execution attempt."""

    result: ExecuteResult | None = None


class ExecutionJobDetail(_ExecutionJobState):
    """Full job response with the next request before the recording details."""

    next_request: dict[str, Any] | None = None
    details_request: dict[str, Any] | None = None
    result: ExecuteResult | None = None


ExecutionJobView = Literal["full", "receipt"]


class ExecutionStepFailureReceipt(BaseModel):
    atom_id: str
    status: str
    error: str | None
    warnings: list[str]


class ExecutionRecordingReceipt(BaseModel):
    run_id: str
    status: str
    short_channel_status: str | None
    failures: list[ExecutionStepFailureReceipt]


class ExecutionResultReceipt(BaseModel):
    total_runs: int = Field(strict=True)
    successful: int = Field(strict=True)
    failed: int = Field(strict=True)
    failure_ids: list[str]
    runs: list[ExecutionRecordingReceipt]


class ExecutionPreviewReceipt(BaseModel):
    record_id: str
    positive: str
    negative: str
    short_channel: Literal["apply", "omit"]


class ExecutionJobReceipt(_ExecutionJobState):
    """Status and next operation, with detail available at status_url."""

    view: Literal["receipt"]
    next_request: dict[str, Any] | None
    details_request: dict[str, Any] | None = None
    result: ExecutionResultReceipt | None
    preview: ExecutionPreviewReceipt | None


class ProjectLockInfo(BaseModel):
    """Current lock status for a project."""

    project_id: str
    locked: bool = False
    operation: str = ""
    holder_id: str = ""
    acquired_at: str = ""
    cross_process: bool = False


class BundleStatus(BaseModel):
    """Extended bundle status with integrity and lock information."""

    project_id: str
    package_path: str = ""
    storage_format: str = "fnirsflow_bundle"
    revision: int = 0
    saved_at: str = ""
    save_reason: str = ""
    size_bytes: int = 0
    integrity_status: str = "unknown"
    last_verified_at: str | None = None
    verification_scope: str | None = None
    integrity_error: str | None = None
    dirty: bool = False
    busy_operation: str | None = None
    lock_owner: str | None = None
    versions: list[dict[str, Any]] = Field(default_factory=list)


class FolderEntry(BaseModel):
    name: str
    path: str
    has_children: bool


class LocalFolderList(BaseModel):
    current: str = ""
    parent: str = ""
    folders: list[FolderEntry] = Field(default_factory=list)


class ProjectDataFolderList(BaseModel):
    parent: str = ""
    folders: list[FolderEntry] = Field(default_factory=list)


class ExampleFlowSummary(BaseModel):
    id: str
    label: str


class ImportedExecution(BaseModel):
    run_id: str
    snapshot_id: str
    record_ids: list[str]


class ImportStatus(BaseModel):
    imported: bool
    read_only: bool
    quarantined_atoms: list[str] = Field(default_factory=list)
    relinked: bool = False
    data_root: str = ""
    dataset_id: str = ""
    execution: ImportedExecution | None = None
    has_results: bool = False


class ResultFile(BaseModel):
    path: str
    data: Any
    size_bytes: int = 0
    returned_rows: int | None = None
    rows_truncated: bool = False


class ResultFigure(BaseModel):
    path: str
    svg: str


class ProjectResults(BaseModel):
    kind: Literal["qc", "channel", "roi", "group", "methods"]
    file_count: int
    returned_file_count: int = 0
    truncated: bool = False
    files: list[ResultFile] = Field(default_factory=list)
    figures: list[ResultFigure] = Field(default_factory=list)


class PackageProfile(BaseModel):
    profile_id: str
    name: str
    description: str
    include_patterns: list[str] = Field(default_factory=list)


class PortDescription(BaseModel):
    model_config = {"populate_by_name": True}

    name: str
    port_schema: str = Field(alias="schema", serialization_alias="schema")
    required: bool


class OperationContract(BaseModel):
    canonical_operation: str
    execution_scope: str
    execution_route: str = "literature_candidate"
    environment_status: str = "not_applicable"
    numerical_equivalence: str = "not_applicable"
    capabilities: list[str] = Field(default_factory=list)
    supported_backends: list[str] = Field(default_factory=list)
    handler_backends: list[str] = Field(default_factory=list)
    artifact_contract: dict[str, Any] = Field(default_factory=dict)
    allow_reviewed_noop: bool = False
    blocked_reason: str | None = None


class AtomImportRequest(BaseModel, extra="forbid"):
    filename: str
    content: str
    preview: bool = False
    python_source: bool = False
    editing_id: str | None = None
    previous_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class AtomSource(BaseModel):
    filename: str
    content: str
    sha256: str


class AtomTestRequest(BaseModel, extra="forbid"):
    content: str = Field(min_length=1, max_length=1_000_000)
    recording: str | None = None


class AtomTestResult(BaseModel):
    input_summary: str
    output_summary: str
    preview: str
    log: str
    duration_ms: int
    sha256: str


class AtomImportItem(BaseModel):
    template_id: str
    name: str
    category: str
    operation: str
    inputs: list[str]
    outputs: list[str]
    default_config: dict[str, Any]
    implementation: str | None
    registered_operation: bool
    python_source_sha256: str | None = None


class AtomTemplate(BaseModel):
    id: str
    atom_type: str
    display_name: str
    category: str
    operation: str
    description: str = ""
    default_config: dict[str, Any] = Field(default_factory=dict)
    parameter_options: dict[str, list[Any]] = Field(default_factory=dict)
    parameter_specs: dict[str, dict[str, Any]] = Field(default_factory=dict)
    default_readiness_status: str = "not_configured"
    default_execution_scope: str = "run"
    input_ports: list[PortDescription] = Field(default_factory=list)
    output_ports: list[PortDescription] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    origin: str = "builtin"
    reference: str = ""
    tags: list[str] = Field(default_factory=list)
    flow_atom_blueprint: dict[str, Any] = Field(default_factory=dict)
    webui_managed: bool = False
    python_source_sha256: str | None = None
    implementation_module: str | None = None
    implementation_callable: str | None = None
    implementation_status: str = "managed"
    capability_manifest: dict[str, Any] | None = None
    operation_contract: OperationContract | None = None
    evidence_conditions: dict[str, Any] = Field(default_factory=dict)
    legacy_template_ids: list[str] = Field(default_factory=list)
    variants: list[AtomTemplate] = Field(default_factory=list)


class EmptyMarkerSpec(BaseModel):
    category: str
    input_schema: str
    output_schema: str
    label: str
    atom_id: str
    template_id: str


class FlowChecklistStep(BaseModel):
    slot_id: str
    label: str
    required: bool
    recommended_template_ids: list[str] = Field(default_factory=list)
    recommended_atom_types: list[str] = Field(default_factory=list)
    default_template_id: str = ""
    alternative_template_ids: list[str] = Field(default_factory=list)
    input_requirements: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    allow_empty_marker: bool = False
    category: str = ""
    guidance: str = ""


class FlowChecklistSummary(BaseModel):
    scenario_id: str
    label: str
    description: str = ""
    version: str
    step_count: int


class FlowChecklist(BaseModel):
    scenario_id: str
    label: str
    description: str = ""
    version: str
    steps: list[FlowChecklistStep] = Field(default_factory=list)


class HealthStatus(BaseModel):
    status: str
    version: str


class VersionHistoryEntry(BaseModel):
    revision: int
    saved_at: str
    reason: str
    current: bool
    path: str
    label: str | None = None


class RevisionLabelUpdate(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None


class DesignBranchRename(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    new_name: str = Field(min_length=1, max_length=128)


class CommitIdResponse(BaseModel):
    commit_id: str


class DesignHistoryStatus(BaseModel):
    head: dict[str, Any] | None = None
    branches: list[dict[str, Any]] = Field(default_factory=list)
    dirty: bool = False


class CheckoutResponse(BaseModel):
    flow: dict[str, Any]
    target: str


class HistoryMigrationReport(BaseModel):
    snapshots_imported: int = 0
    snapshots_skipped: int = 0
    revisions_imported: int = 0
    revisions_skipped: int = 0
    objects_deduplicated: int = 0
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    success: bool


class AIDraftSettings(BaseModel):
    model_config = {"extra": "allow"}

    mode: str = "template"
    provider_id: str = ""
    provider: str = ""
    base_url: str = ""
    model: str = ""
    organization: str = ""
    project: str = ""
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_seconds: float = 60
    api_key_present: bool = False


class AIEndpointTestRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=256)


class AIEndpointTestResult(BaseModel):
    endpoint: str
    model: str
    latency_ms: int


class AITaskEventLabel(BaseModel):
    name: str
    recordings: int


class AITaskEventCoverage(BaseModel):
    recordings: int
    labels: list[AITaskEventLabel]
    unreadable_recordings: int


AIConfirmationItem = Annotated[str, StringConstraints(min_length=1, max_length=MAX_CONFIRMATION_ITEM_LENGTH)]


class GenerateAIDraftRequest(BaseModel):
    scenario: Literal["task", "resting_state", "machine_learning", "real_world", "hyperscanning", "multi_site"]
    study_name: str = Field(default="", max_length=256)
    data_format: str = Field(default="snirf", max_length=40)
    conditions: list[str] = Field(default_factory=list, max_length=64)
    research_intent: str = Field(default="", max_length=1600)
    assumptions: list[str] = Field(default_factory=list)
    user_confirmations: list[AIConfirmationItem] = Field(default_factory=list, max_length=64)
    ai_settings: AIDraftSettings | None = None


class ConfirmAIDraftRequest(BaseModel):
    draft_id: str = Field(min_length=1)
    confirmed_by: str = Field(default="", max_length=256)
    confirmed_parameters: list[AIConfirmationItem] = Field(default_factory=list, max_length=MAX_CONFIRMATION_ITEMS)


class AIParticipantMappingRequest(AIEndpointTestRequest):
    path: str = Field(min_length=1, max_length=4096)
    grouping_intent: str = Field(min_length=1, max_length=1600)
    allow_header_sharing: Literal[True]


class AIParticipantColumnMap(BaseModel):
    model_config = {"extra": "forbid"}

    id_column: str = Field(min_length=1)
    group_column: str | None
    label_column: str | None


class AIAssistanceNotes(BaseModel):
    model_config = {"extra": "forbid"}

    explanation: str = Field(max_length=800)
    questions: list[str] = Field(max_length=6)
    provenance: AIAdviceProvenance | None = None


class AIParticipantAdvice(AIAssistanceNotes):
    column_map: AIParticipantColumnMap
    group_candidates: list[str] = Field(default_factory=list, max_length=8)
    withheld_header_count: int = 0


class AIAtomParameterRequest(AIEndpointTestRequest):
    template_id: str = Field(min_length=1, max_length=256)
    current_values: dict[str, Any] = Field(max_length=128)
    intent: str = Field(default="", max_length=1600)
    sampling_rate_hz: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class AIAtomParameterAdvice(AIAssistanceNotes):
    parameters: dict[str, Any] = Field(max_length=128)
    warnings: list[str] = Field(default_factory=list, max_length=8)


class AIDraftFlow(BaseModel):
    model_config = {"extra": "allow"}

    flow_id: str
    name: str
    description: str = ""
    flow_atoms: list[dict[str, Any]] = Field(default_factory=list)
    edges: list[dict[str, Any]] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AIDraftEnvelope(BaseModel):
    status: str
    draft: AIDraftFlow


class AIDraftPending(BaseModel):
    status: Literal["draft_pending"]
    flow_id: str
    ai_generation: dict[str, Any]
    imported_to_flow: Literal[False]
    message: str


class AIDraftConfirmed(BaseModel):
    status: Literal["draft_confirmed"]
    flow_id: str
    confirmed_by: str
    confirmed_count: int
    flow: AIDraftFlow
    flow_version: str


class AIDraftValidation(BaseModel):
    status: str
    flow_id: str
    valid: bool
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    risks: list[dict[str, Any]] = Field(default_factory=list)
    readiness: ReadinessResult
