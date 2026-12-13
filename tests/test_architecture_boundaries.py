"""Regression tests for package dependency direction."""

import ast
import re
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "fnirs_flow"

# This allowlist documents the intended modular-monolith dependency graph.
# Lower layers may never depend on ``api`` or ``cli`` (enforced separately).
# The ``api`` package is listed so its outbound edges stay explicit; CLI root
# modules are not packages and are covered by their own tests.
ALLOWED_INTERNAL_DEPENDENCIES: dict[str, set[str]] = {
    "application": {
        "ai", "compiler", "data", "domain", "execution", "exporters", "flow", "history",
        "infrastructure", "validation", "recommendation", "registry", "resources",
    },
    "flow": {"reporting"},  # RiskItem/ReadinessResult live in reporting.readiness.
    "validation": {"flow", "registry", "reporting", "security"},
    "security": {"flow", "reporting"},
    "domain": {"flow"},  # Project contracts and Flow policy above the Flow models.
    "infrastructure": {"domain", "history"},
    "analysis": set(),
    "data": {"infrastructure"},
    "evidence": {"infrastructure"},
    "recommendation": {"evidence"},
    "registry": {"adapters", "dependencies", "flow", "infrastructure", "settings", "validation"},
    # The compiler reads operation contracts and freezes catalogue declarations.
    # Report writers take plan and validation data without importing orchestration.
    "compiler": {"dependencies", "execution", "flow", "infrastructure", "registry", "reporting", "validation"},
    # Processed-Hb orchestration consumes the dedicated scientific-analysis
    # kernel; execution remains the owner of I/O and task fan-out.
    "execution": {"acquisition", "adapters", "analysis", "data", "domain", "flow", "infrastructure",
                  "processed_hb", "registry", "reporting", "settings"},
    "acquisition": {"adapters"},
    "exporters": {"execution", "infrastructure", "reporting", "validation"},
    "reporting": set(),
    # Plugin adapters translate external formats and emit the domain artifact
    # and provenance contracts; they must not import the execution runtime.
    "adapters": {"acquisition", "analysis", "data", "domain", "flow", "infrastructure", "settings"},
    "ai": {"domain", "flow", "registry", "resources", "validation"},
    # The HTTP interface is a top-level composition root. Listing its outbound
    # edges keeps accidental imports from lower layers out of the package.
    "api": {
        "adapters", "ai", "application", "data", "dependencies", "evidence", "execution", "exporters", "flow",
        "history", "infrastructure", "recommendation", "registry", "settings", "validation",
    },
    "dependencies": {"adapters", "execution", "infrastructure", "registry", "settings"},
    "history": {"domain", "flow"},
    "processed_hb": {"analysis", "data", "infrastructure"},
}

# Reverse or bidirectional package edges that predate the current layering
# rules. Tests below fail when the number of source files grows, so cleanup is
# monotonic: an edge may disappear but no new file may join it.
LEGACY_REVERSE_EDGE_FILE_BASELINE: dict[tuple[str, str], int] = {
    ("infrastructure", "application"): 0,
    ("adapters", "execution"): 0,
    ("flow", "validation"): 0,
    ("security", "validation"): 0,
    ("history", "infrastructure"): 1,  # Only the filesystem history store takes a cross-process lease.
}

# Attributes that belong to ProjectStore's implementation. Interface and
# application packages must reach it through the public ProjectStore surface.
PROJECT_STORE_INTERNAL_ATTRIBUTES = frozenset({"_base_dir", "_bundles"})

# The CLI is an interface over application services. Only the ``serve``
# composition root in cli_commands.py may import the HTTP package.
CLI_API_IMPORT_ALLOWLIST = frozenset({"cli_commands.py"})

# ProjectStore used to be a single 958-line class. Keep the facade thin and
# each responsibility module bounded so the monolith cannot grow back.
STORE_MODULE_LINE_LIMITS = {
    "infrastructure/project_store.py": 200,
    "infrastructure/store/read.py": 320,
    "infrastructure/store/write.py": 400,
    "infrastructure/store/bundle.py": 240,
    "infrastructure/store/history.py": 200,
}

# The processed-Hb branch used to be one 1189-line module. Loading, publishing,
# and runtime helpers now live in focused stage modules.
PROCESSED_HB_MODULE_LINE_LIMITS = {
    "execution/processed_hb_pipeline.py": 900,
    "execution/processed_hb_publish.py": 280,
    "execution/processed_hb_preflight.py": 200,
    "execution/processed_hb_runtime.py": 120,
}


# Keep package exceptions scoped to their existing files and imports.
CROSS_PACKAGE_IMPORT_EXCEPTIONS = {
    # Participant manifests and package exports share the portable advice receipt.
    "data/participant_tables.py": {"fnirs_flow.domain.ai_models.AIAcceptedAdvice"},
    "exporters/package_exporter.py": {"fnirs_flow.domain.ai_models.AIAcceptedAdvice"},
    # Preserve pre-refactor imports without putting project orchestration in AI.
    "ai/task_events.py": {"fnirs_flow.application.task_events.read_task_event_coverage"},
    "ai/webui_assistance.py": {
        "fnirs_flow.application.ai_assistance.suggest_atom_parameters",
        "fnirs_flow.application.ai_assistance.suggest_participant_mapping",
    },
    "reporting/qc_artifacts.py": {"fnirs_flow.infrastructure.qc_artifacts.iter_recording_qc_files"},
    # Legacy project-scope operations call two leaf export entry points.
    "execution/project_data_export.py": {
        "fnirs_flow.exporters.package_exporter.export_package",
        "fnirs_flow.exporters.reportlets.generate_project_report",
    },
    # The filesystem history store shares the platform lock used by project writes.
    "history/zip_json_store.py": {"fnirs_flow.infrastructure.concurrency.try_open_file_lock"},
}


def _absolute_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = ".".join(path.parent.relative_to(PROJECT_ROOT).parts)
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.module is None:
                parent = resolve_name("." * node.level, package)
                imports.update(f"{parent}.{alias.name}" for alias in node.names)
            elif node.module:
                parent = resolve_name("." * node.level + node.module, package)
                imports.add(parent)
                imports.update(f"{parent}.{alias.name}" for alias in node.names)
    return imports


def _visible_source_files(root: Path, pattern: str) -> list[Path]:
    return [
        path
        for path in root.rglob(pattern)
        if path.is_file() and not is_macos_metadata_path(path.relative_to(PROJECT_ROOT))
    ]


def test_lower_layers_do_not_import_api() -> None:
    violations: list[str] = []
    for package in ("application", "flow", "validation", "security", "data", "execution", "exporters", "reporting"):
        for path in _visible_source_files(PACKAGE_ROOT / package, "*.py"):
            for imported in _absolute_imports(path):
                if imported == "fnirs_flow.api" or imported.startswith("fnirs_flow.api."):
                    violations.append(f"{path.relative_to(PROJECT_ROOT)} -> {imported}")
    assert not violations, "Lower-layer API imports found:\n" + "\n".join(violations)


def test_infrastructure_does_not_import_api() -> None:
    violations = [
        f"{path.relative_to(PROJECT_ROOT)} -> {imported}"
        for path in _visible_source_files(PACKAGE_ROOT / "infrastructure", "*.py")
        for imported in _absolute_imports(path)
        if imported == "fnirs_flow.api" or imported.startswith("fnirs_flow.api.")
    ]
    assert not violations, "Infrastructure API imports found:\n" + "\n".join(violations)


def test_application_does_not_import_api() -> None:
    violations = [
        f"{path.relative_to(PROJECT_ROOT)} -> {imported}"
        for path in _visible_source_files(PACKAGE_ROOT / "application", "*.py")
        for imported in _absolute_imports(path)
        if imported == "fnirs_flow.api" or imported.startswith("fnirs_flow.api.")
    ]
    assert not violations, "Application API imports found:\n" + "\n".join(violations)


def test_cross_package_dependencies_match_allowlist() -> None:
    violations: list[str] = []
    for package, allowed in ALLOWED_INTERNAL_DEPENDENCIES.items():
        for path in _visible_source_files(PACKAGE_ROOT / package, "*.py"):
            imports = _absolute_imports(path)
            exceptions = CROSS_PACKAGE_IMPORT_EXCEPTIONS.get(path.relative_to(PACKAGE_ROOT).as_posix(), set())
            imports -= exceptions
            for module in {entry.rsplit(".", 1)[0] for entry in exceptions}:
                if not any(name.startswith(f"{module}.") for name in imports):
                    imports.discard(module)
            for imported in imports:
                if not imported.startswith("fnirs_flow."):
                    continue
                target = imported.split(".", 2)[1]
                if target.startswith("__"):
                    continue  # fnirs_flow.__version__ and similar module attributes.
                if target != package and target not in allowed:
                    violations.append(f"{path.relative_to(PROJECT_ROOT)} -> {target}")
    assert not violations, "Undeclared cross-package imports found:\n" + "\n".join(sorted(violations))


def _imported_packages(path: Path) -> set[str]:
    return {
        imported.split(".", 2)[1]
        for imported in _absolute_imports(path)
        if imported.startswith("fnirs_flow.") and not imported.split(".", 2)[1].startswith("__")
    }


def test_legacy_reverse_dependencies_do_not_grow() -> None:
    """Ratchet legacy bidirectional edges: they may shrink, never grow."""
    current = {edge: 0 for edge in LEGACY_REVERSE_EDGE_FILE_BASELINE}
    for source, target in LEGACY_REVERSE_EDGE_FILE_BASELINE:
        for path in _visible_source_files(PACKAGE_ROOT / source, "*.py"):
            if target in _imported_packages(path):
                current[(source, target)] += 1
    grown = [
        f"{source} -> {target}: {current[(source, target)]} files (baseline {baseline})"
        for (source, target), baseline in LEGACY_REVERSE_EDGE_FILE_BASELINE.items()
        if current[(source, target)] > baseline
    ]
    assert not grown, "New reverse package dependencies found:\n" + "\n".join(grown)


def test_interface_and_application_code_does_not_touch_project_store_internals() -> None:
    """ProjectStore is reached through its public surface, never private fields."""
    violations: list[str] = []
    guarded_packages = (
        "api", "application", "compiler", "execution", "exporters", "registry", "adapters", "history", "validation",
    )
    for package in guarded_packages:
        for path in _visible_source_files(PACKAGE_ROOT / package, "*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute):
                    continue
                if node.attr in PROJECT_STORE_INTERNAL_ATTRIBUTES:
                    violations.append(f"{path.relative_to(PROJECT_ROOT)} -> .{node.attr}")
                elif node.attr == "_lock" and ast.unparse(node.value).rstrip("()").endswith("store"):
                    violations.append(f"{path.relative_to(PROJECT_ROOT)} -> store._lock")
    assert not violations, "ProjectStore internals accessed from outside infrastructure:\n" + "\n".join(violations)


def _assert_module_limits(limits: dict[str, int]) -> None:
    oversized = []
    for relative, limit in limits.items():
        path = PACKAGE_ROOT / relative
        count = len(path.read_text(encoding="utf-8").splitlines())
        if count > limit:
            oversized.append(f"{relative}: {count} lines (limit {limit})")
    assert not oversized, "Oversized modules found:\n" + "\n".join(oversized)


def test_cli_modules_do_not_import_api_except_serve_composition_root() -> None:
    violations = [
        f"{path.name} -> {imported}"
        for path in sorted(PACKAGE_ROOT.glob("cli*.py"))
        if path.name not in CLI_API_IMPORT_ALLOWLIST
        for imported in _absolute_imports(path)
        if imported == "fnirs_flow.api" or imported.startswith("fnirs_flow.api.")
    ]
    assert not violations, "CLI modules imported the HTTP package:\n" + "\n".join(violations)


def test_project_store_modules_stay_within_size_limits() -> None:
    _assert_module_limits(STORE_MODULE_LINE_LIMITS)


def test_processed_hb_modules_stay_within_size_limits() -> None:
    _assert_module_limits(PROCESSED_HB_MODULE_LINE_LIMITS)


def test_api_routers_are_isolated_modules() -> None:
    router_files = _visible_source_files(PACKAGE_ROOT / "api" / "routers", "*.py")
    assert {path.stem for path in router_files} >= {
        "registry",
        "progress",
        "diagnostics",
        "dependencies",
        "history",
        "packages",
        "discovery",
        "projects",
        "execution",
        "results",
        "ai",
    }


def test_public_record_execution_does_not_import_fixed_event_models() -> None:
    excluded_modules = ("fnirs_flow.processed_hb.modeling", "fnirs_flow.processed_hb.pipeline")
    violations = [
        f"{path.relative_to(PROJECT_ROOT)} -> {imported}"
        for path in _visible_source_files(PACKAGE_ROOT / "execution", "*.py")
        for imported in _absolute_imports(path)
        if imported in excluded_modules
    ]
    assert not violations, "Fixed-event imports found in public execution:\n" + "\n".join(violations)


def test_legacy_uri_imports_share_canonical_objects() -> None:
    from fnirs_flow.api.uri import ProjectURI as LegacyProjectURI
    from fnirs_flow.api.uri import URIBindingStore as LegacyURIBindingStore
    from fnirs_flow.infrastructure.uri import ProjectURI, URIBindingStore

    assert LegacyProjectURI is ProjectURI
    assert LegacyURIBindingStore is URIBindingStore


def test_legacy_result_output_imports_share_canonical_models() -> None:
    from fnirs_flow.execution.result_outputs import ROIResult
    from fnirs_flow.exporters.outputs import ROIResult as LegacyROIResult

    assert LegacyROIResult is ROIResult


def test_execution_service_reexports_canonical_models() -> None:
    from fnirs_flow.execution.models import ExecutionRequest, RunExecutionResult
    from fnirs_flow.execution.service import ExecutionRequest as LegacyExecutionRequest
    from fnirs_flow.execution.service import RunExecutionResult as LegacyRunExecutionResult

    assert LegacyExecutionRequest is ExecutionRequest
    assert LegacyRunExecutionResult is RunExecutionResult


def test_compiler_builds_operation_contracts_without_loading_runtime() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from fnirs_flow.compiler.compiler import create_default_registry

registry = create_default_registry()
assert registry.get("pearson").handler_factory_for("mne_nirs") is not None
assert registry.get("1d_cnn_classification").handler_factory_for("mne_nirs") is not None
contract_modules = {
    "dag_payload", "operation_contracts", "operations", "scientific_handlers",
}
loaded = {
    name.removeprefix("fnirs_flow.execution.") for name in sys.modules
    if name.startswith("fnirs_flow.execution.")
}
assert loaded <= contract_modules, sorted(loaded - contract_modules)
""",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_migrated_compatibility_modules_reexport_canonical_objects() -> None:
    from fnirs_flow.adapters.mne_nirs_preprocessing import filter_raw
    from fnirs_flow.adapters.mne_nirs_steps import filter_raw as legacy_filter_raw
    from fnirs_flow.data.group_analysis import fit_group_glm
    from fnirs_flow.data.participant_tables import ParticipantTable
    from fnirs_flow.data.participants import ParticipantTable as LegacyParticipantTable
    from fnirs_flow.data.participants import fit_group_glm as legacy_fit_group_glm

    assert legacy_filter_raw is filter_raw
    assert LegacyParticipantTable is ParticipantTable
    assert legacy_fit_group_glm is fit_group_glm


def test_production_code_does_not_import_migrated_compatibility_modules() -> None:
    compatibility_modules = {
        "fnirs_flow.data.participants",
        "fnirs_flow.adapters.mne_nirs_steps",
    }
    violations = []
    for path in _visible_source_files(PACKAGE_ROOT, "*.py"):
        if path.name in {"participants.py", "mne_nirs_steps.py"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in compatibility_modules:
                violations.append(f"{path.relative_to(PROJECT_ROOT)} -> {node.module}")
    assert not violations, "Compatibility implementation imports found:\n" + "\n".join(violations)


def test_legacy_filesystem_imports_share_canonical_helpers() -> None:
    from fnirs_flow.filesystem import is_macos_metadata_path as legacy_helper
    from fnirs_flow.infrastructure.filesystem import is_macos_metadata_path

    assert legacy_helper is is_macos_metadata_path


def test_legacy_project_data_root_store_is_canonical() -> None:
    from fnirs_flow.api.projects import ProjectDataRootStore as LegacyProjectDataRootStore
    from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore

    assert LegacyProjectDataRootStore is ProjectDataRootStore


def test_legacy_project_imports_share_canonical_objects() -> None:
    from fnirs_flow.api import project_use_cases as legacy_bindings
    from fnirs_flow.api import projects as legacy_api
    from fnirs_flow.application import (
        data_use_cases,
        errors,
        execution_use_cases,
        flow_use_cases,
        package_use_cases,
        project_flow,
        project_use_cases,
    )
    from fnirs_flow.application.project_service import ProjectUseCases
    from fnirs_flow.infrastructure import project_store

    for module, names in (
        (data_use_cases, ("discover_project_data", "import_project_participant_table", "load_project_discover_result")),
        (errors, ("ProjectReadOnlyError", "ProjectCreationConflictError", "StaleCompiledPlanError")),
        (execution_use_cases, ("dry_run_project", "execute_project_runs", "get_project_status",
                               "validate_project_execution")),
        (flow_use_cases, ("validate_project_flow", "compile_project_flow", "load_project_compile_result",
                          "compile_project_flow_to_staging", "create_snapshot")),
        (package_use_cases, ("export_project_package", "load_flow_from_compiled_package")),
        (project_flow, ("get_import_metadata", "assert_project_editable")),
        (project_store, ("ProjectStore",)),
    ):
        for name in names:
            assert getattr(legacy_api, name) is getattr(project_use_cases, name) is getattr(module, name)

    assert legacy_bindings.APIProjectUseCases is ProjectUseCases
    port = legacy_bindings.APIProjectUseCases()
    assert port.validate is flow_use_cases.validate_project_flow
    assert port.compile is flow_use_cases.compile_project_flow
    assert port.discover is data_use_cases.discover_project_data
    assert port.dry_run is execution_use_cases.dry_run_project
    assert port.execute is execution_use_cases.execute_project_runs


def test_project_workflows_use_canonical_modules() -> None:
    compatibility = {"fnirs_flow.api.projects", "fnirs_flow.application.project_use_cases"}
    api_shim = PACKAGE_ROOT / "api" / "projects.py"
    violations = [
        f"{path.relative_to(PROJECT_ROOT)} -> {imported}"
        for path in _visible_source_files(PACKAGE_ROOT, "*.py")
        if path != api_shim
        for imported in sorted(_absolute_imports(path) & compatibility)
    ]
    assert not violations, "Project compatibility imports found:\n" + "\n".join(violations)

    repository_imports = _absolute_imports(PACKAGE_ROOT / "infrastructure" / "project_store.py")
    orchestration = {
        f"fnirs_flow.application.{module}_use_cases" for module in ("data", "execution", "flow", "package")
    }
    assert not repository_imports & orchestration


def test_domain_models_do_not_parse_legacy_flow_or_dag_fields() -> None:
    """Legacy payload names belong to explicit version-conversion modules."""
    model_paths = [
        PACKAGE_ROOT / "flow" / "atoms.py",
        PACKAGE_ROOT / "flow" / "models.py",
        PACKAGE_ROOT / "compiler" / "execution_dag.py",
    ]
    forbidden = ("AliasChoices", "validation_alias")
    violations = [
        f"{path.relative_to(PROJECT_ROOT)} contains {token}"
        for path in model_paths
        for token in forbidden
        if token in path.read_text(encoding="utf-8")
    ]
    assert not violations, "Domain-model compatibility parsing found:\n" + "\n".join(violations)


def test_frontend_flow_compatibility_is_centralized() -> None:
    source_root = PROJECT_ROOT / "webui" / "src"
    compatibility_module = source_root / "features" / "flow" / "normalization.ts"
    legacy_access = re.compile(r"\batom\.type\b|\bflow\.nodes\b|\bpayload\.nodes\b")
    violations = [
        str(path.relative_to(PROJECT_ROOT))
        for path in _visible_source_files(source_root, "*.ts*")
        if path != compatibility_module and legacy_access.search(path.read_text(encoding="utf-8"))
    ]
    assert not violations, "Frontend legacy Flow parsing found outside normalization.ts:\n" + "\n".join(violations)


def test_documented_public_model_imports_remain_available() -> None:
    """Smoke the stable model names listed in the public API contract."""
    from fnirs_flow.execution.failures import ActionAttempt, FailureRecord
    from fnirs_flow.flow.models import AdapterDefinition, FlowEdge, FlowGraph, FlowNode, NodePort

    assert FlowGraph and FlowNode and FlowEdge and NodePort and AdapterDefinition
    assert ActionAttempt and FailureRecord
