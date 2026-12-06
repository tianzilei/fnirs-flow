"""Compatibility exports for project storage and application operations."""

from fnirs_flow.application.data_use_cases import (
    discover_project_data,
    import_project_participant_table,
    list_project_data_folders,
    load_data_manifest,
    load_project_discover_result,
    resolve_project_data_path,
)
from fnirs_flow.application.errors import (
    ProjectCreationConflictError,
    ProjectDataNotReadyError,
    ProjectDescriptionNotPortableError,
    ProjectQuarantineError,
    ProjectReadOnlyError,
    StaleCompiledPlanError,
)
from fnirs_flow.application.execution_use_cases import (
    dry_run_compiled_project,
    dry_run_project,
    execute_project_runs,
    get_project_status,
    validate_project_execution,
)
from fnirs_flow.application.flow_use_cases import (
    compile_flow_payload,
    compile_project_flow,
    compile_project_flow_to_staging,
    create_snapshot,
    load_project_compile_result,
    validate_flow_payload,
    validate_project_flow,
)
from fnirs_flow.application.guided_writes import save_guided_write_receipt
from fnirs_flow.application.models import (
    ArtifactSummary,
    AtomResultSummary,
    CompileResult,
    DiscoverResult,
    DryRunResult,
    ExecuteResult,
    ExportResult,
    ProjectRead,
    ProjectSnapshot,
    ProjectStatus,
    RunSummary,
    ValidationResult,
)
from fnirs_flow.application.package_use_cases import (
    export_project_package,
    load_flow_from_compiled_package,
)
from fnirs_flow.application.ports.project_repository import ProjectRepository
from fnirs_flow.application.project_flow import (
    assert_project_editable,
    get_import_metadata,
)
from fnirs_flow.compiler.execution_dag import ExecutionDag
from fnirs_flow.execution.dag_payload import (
    execution_atoms,
    normalize_execution_dag_payload,
)
from fnirs_flow.flow.serialization import normalize_flow_payload
from fnirs_flow.flow.snapshots import ProjectSnapshot as Snapshot
from fnirs_flow.history.service import HistoryService
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore
from fnirs_flow.infrastructure.concurrency import get_lock_registry
from fnirs_flow.infrastructure.filesystem import (
    is_macos_metadata_path,
    is_visible_data_file,
    remove_macos_metadata_paths,
)
from fnirs_flow.infrastructure.portability import (
    contains_absolute_local_path,
    is_absolute_local_path,
    normalize_project_relative_path,
)
from fnirs_flow.infrastructure.project_bundle import (
    ProjectBundleError,
    ProjectBundleManager,
)
from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.infrastructure.uri import URIBindingStore

_load_data_manifest = load_data_manifest

__all__ = [
    "ArtifactSummary",
    "AtomResultSummary",
    "CompileResult",
    "DiscoverResult",
    "DryRunResult",
    "ExecuteResult",
    "ExecutionDag",
    "ExportResult",
    "HistoryService",
    "ProjectBundleError",
    "ProjectBundleManager",
    "ProjectCreationConflictError",
    "ProjectDataNotReadyError",
    "ProjectDataRootStore",
    "ProjectDescriptionNotPortableError",
    "ProjectQuarantineError",
    "ProjectRead",
    "ProjectReadOnlyError",
    "ProjectRepository",
    "ProjectSnapshot",
    "ProjectStatus",
    "ProjectStore",
    "RunSummary",
    "Snapshot",
    "StaleCompiledPlanError",
    "URIBindingStore",
    "ValidationResult",
    "ZipJsonHistoryStore",
    "assert_project_editable",
    "compile_flow_payload",
    "compile_project_flow",
    "compile_project_flow_to_staging",
    "contains_absolute_local_path",
    "create_snapshot",
    "discover_project_data",
    "dry_run_compiled_project",
    "dry_run_project",
    "execute_project_runs",
    "execution_atoms",
    "export_project_package",
    "get_import_metadata",
    "get_lock_registry",
    "get_project_status",
    "import_project_participant_table",
    "is_absolute_local_path",
    "is_macos_metadata_path",
    "is_visible_data_file",
    "list_project_data_folders",
    "load_flow_from_compiled_package",
    "load_project_compile_result",
    "load_project_discover_result",
    "normalize_execution_dag_payload",
    "normalize_flow_payload",
    "normalize_project_relative_path",
    "remove_macos_metadata_paths",
    "resolve_project_data_path",
    "save_guided_write_receipt",
    "validate_flow_payload",
    "validate_project_execution",
    "validate_project_flow",
]
