"""Flow validation and compilation use cases."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fnirs_flow.application.errors import StaleCompiledPlanError
from fnirs_flow.application.models import CompileResult, ProjectSnapshot, ValidationResult
from fnirs_flow.application.ports.project_repository import (
    ProjectEdit,
    ProjectRepository,
    TransactionalProjectRepository,
)
from fnirs_flow.application.project_flow import assert_project_editable, get_import_metadata, prepare_project_flow
from fnirs_flow.compiler.execution_dag import ExecutionDag
from fnirs_flow.domain.errors import ProjectBundleError
from fnirs_flow.domain.project_flow import preserve_guided_setup
from fnirs_flow.execution.dag_payload import normalize_execution_dag_payload
from fnirs_flow.infrastructure.filesystem import is_visible_data_file
from fnirs_flow.infrastructure.project_store import ProjectStore
from fnirs_flow.resources import load_example_flow as load_example_flow

if TYPE_CHECKING:
    from fnirs_flow.compiler.compiler import CompileResult as CompiledFlow


def validate_flow_payload(flow: dict[str, Any]) -> Any:
    """Validate a Flow payload independently of its interface adapter."""
    from fnirs_flow.validation.api import validate_flow

    return validate_flow(flow)


def check_flow(flow: dict[str, Any]) -> ValidationResult:
    if not flow:
        return ValidationResult(is_valid=False, errors=["No flow found for project"])
    report = validate_flow_payload(flow)
    return ValidationResult(
        is_valid=report.is_valid and not report.has_fatal_risks,
        errors=report.errors,
        warnings=report.warnings,
        risks=[risk.model_dump() for risk in report.risks],
    )


def validation_state(flow: dict[str, Any], result: ValidationResult, revision: int) -> dict[str, Any]:
    return {
        "validation_result": result.model_dump(),
        "validated_flow": flow if result.is_valid else {},
        "validated_revision": revision if result.is_valid else 0,
    }


def preview_flow_validation(flow: dict[str, Any], saved_flow: dict[str, Any]) -> ValidationResult:
    try:
        prepared = prepare_project_flow(preserve_guided_setup(flow, saved_flow))
    except ProjectBundleError as exc:
        return ValidationResult(is_valid=False, errors=[str(exc)])
    return check_flow(prepared)


def compile_flow_payload(flow: dict[str, Any], outdir: str | Path) -> CompiledFlow:
    """Compile a Flow payload independently of its interface adapter."""
    from fnirs_flow.compiler.compiler import compile_flow

    return compile_flow(flow, outdir)


class FlowUseCases:
    def __init__(self, *, validate: Callable[..., Any], compile: Callable[..., Any]) -> None:
        self._validate = validate
        self._compile = compile

    def validate(self, repository: Any, project_id: str) -> Any:
        return self._validate(repository, project_id)

    def compile(self, repository: Any, project_id: str, **kwargs: Any) -> Any:
        return self._compile(repository, project_id, **kwargs)


def validate_project_flow(store: ProjectRepository, project_id: str) -> ValidationResult:
    """Validate and record the same revision of the project's flow."""
    edit: AbstractContextManager[ProjectEdit | None]
    if isinstance(store, TransactionalProjectRepository):
        if not store.project_exists(project_id):
            return ValidationResult(is_valid=False, errors=["No flow found for project"])
        edit = store.edit_project(project_id, "project_state_updated")
    else:
        edit = nullcontext()
    with edit as transaction:
        flow = store.get_flow(project_id)
        if flow is None:
            return ValidationResult(is_valid=False, errors=["No flow found for project"])
        result = check_flow(flow)
        store.update_state(
            project_id,
            **validation_state(flow, result, int(getattr(store.get(project_id), "revision", 0))),
        )
        if transaction is not None:
            transaction.commit()
    return result


def compile_project_flow_to_staging(store: ProjectStore, project_id: str, output_dir: Path) -> CompiledFlow | None:
    """Compile the current Flow inside the caller's project transaction."""
    flow = store.get_flow(project_id)
    if not flow:
        return None
    result = compile_flow_payload(flow, output_dir)
    # The prepared plan and its receipt become visible in the next bundle revision.
    store.update_state(project_id, compiled_revision=store.read_current_revision(project_id) + 1)
    return result


def compile_project_flow(
    store: ProjectStore,
    project_id: str,
    *,
    base_revision: int | None = None,
) -> CompileResult | None:
    """Compile a project's flow to plan/dag.

    Outputs are written to ``<project>/outputs/compiled/``.
    """
    if not store.get_flow(project_id):
        return None

    with store.write_transaction(project_id, "compile", base_revision=base_revision) as tx:
        assert_project_editable(store, project_id)
        result = compile_project_flow_to_staging(store, project_id, tx.output_dir)
        if result is None:
            return None
        revision = int(tx.commit()["revision"])

    compiled_dir = store.get_output_dir(project_id) / "compiled"
    atom_types = list({atom.atom_type for atom in result.execution_dag.atoms})
    node_by_id = {atom.atom_id: atom for atom in result.execution_dag.atoms}
    dag_layers = [
        [
            {
                "id": node.atom_id,
                "atom_type": node.atom_type,
                "operation": node.operation or "",
            }
            for atom_id in layer
            if (node := node_by_id.get(atom_id)) is not None
        ]
        for layer in result.execution_dag.execution_layers
    ]

    return CompileResult(
        flow_id=result.flow_graph.flow_id,
        revision=revision,
        steps=len(result.execution_dag.atoms),
        layers=len(result.execution_dag.execution_layers),
        output_files=[f.name for f in sorted(compiled_dir.iterdir()) if is_visible_data_file(f, root=compiled_dir)],
        dag_layers=dag_layers,
        atoms=len(result.execution_dag.atoms),
        atom_types=sorted(atom_types),
    )


def load_project_compile_result(store: ProjectStore, project_id: str) -> CompileResult | None:
    """Read the plan, DAG and compilation revision from one committed bundle."""
    if store.get(project_id) is None:
        return None
    committed = store.read_committed_outputs(project_id, "compiled", ("plan.json", "execution_dag.json"))
    if committed is None:
        return None
    metadata, outputs, output_files = committed
    plan = outputs["plan.json"]
    dag = outputs["execution_dag.json"]

    execution_dag = ExecutionDag.model_validate(normalize_execution_dag_payload(dag))
    nodes = [atom.model_dump(mode="json", exclude_none=True) for atom in execution_dag.atoms]
    layers = execution_dag.execution_layers
    node_by_id = {str(node.get("atom_id") or node.get("id")): node for node in nodes}
    dag_layers = [
        [
            {
                "id": str(node.get("atom_id") or atom_id),
                "atom_type": str(node.get("atom_type") or ""),
                "operation": str(node.get("operation") or ""),
            }
            for atom_id in layer
            if (node := node_by_id.get(str(atom_id))) is not None
        ]
        for layer in layers
    ]
    atom_types = sorted({str(node.get("atom_type") or "") for node in nodes if node.get("atom_type")})
    return CompileResult(
        flow_id=str(plan.get("flow_id") or dag.get("flow_id") or ""),
        revision=int(metadata.get("state", {}).get("compiled_revision", 0)),
        steps=len(nodes),
        layers=len(layers),
        output_files=output_files,
        dag_layers=dag_layers,
        atoms=len(nodes),
        atom_types=atom_types,
    )


def read_compiled_documents(directory: Path) -> dict[str, dict[str, Any]]:
    """Read each compiler output only once for status and integrity checks."""
    documents = {
        name: json.loads((directory / name).read_text(encoding="utf-8"))
        for name in ("flow.json", "plan.json", "execution_dag.json")
    }
    if not all(isinstance(doc, dict) and doc for doc in documents.values()):
        raise ValueError("Expected nonempty Flow, plan and execution DAG objects")
    return documents


def verify_compiled_documents(directory: Path, documents: dict[str, dict[str, Any]], *, read_only: bool) -> None:
    """Check the documents together before trusting an authored compilation."""
    from fnirs_flow.domain.canonical_json import canonical_json_sha256

    receipt = directory / "reproducibility_manifest.json"
    # Portable imports are verified at import and can have rewritten paths.
    # Older local compilers did not always write a reproducibility manifest.
    if not read_only and (documents["plan.json"].get("schema_version") == "0.2.0" or receipt.exists()):
        record = json.loads(receipt.read_text(encoding="utf-8"))
        hashes = record.get("canonical_json_sha256") if isinstance(record, dict) else None
        if not isinstance(hashes, dict) or any(
            hashes.get(name) != canonical_json_sha256(doc) for name, doc in documents.items()
        ):
            raise ValueError("Compiled documents do not match the compiler's recorded digests")


def record_compiled_trust(directory: Path) -> None:
    """Refresh only the content hashes after a verified, transactional trust decision."""
    from fnirs_flow.domain.canonical_json import canonical_json_sha256

    receipt = directory / "reproducibility_manifest.json"
    if receipt.is_file():
        record = json.loads(receipt.read_text(encoding="utf-8"))
        hashes = {name: canonical_json_sha256(doc) for name, doc in read_compiled_documents(directory).items()}
        record["canonical_json_sha256"].update(hashes)
        record["flow_hash"] = hashes["flow.json"]
        receipt.write_text(json.dumps(record, indent=2), encoding="utf-8")


def assert_compiled_plan_current(store: ProjectStore, project_id: str) -> None:
    """Fail closed when a run/export action targets an obsolete compiled plan."""
    from fnirs_flow.compiler.matching import flows_match

    flow = store.get_flow(project_id)
    if flow is None or not flow:
        return
    plan_path = store.get_output_dir(project_id) / "compiled" / "plan.json"
    if not plan_path.exists() and not (plan_path.parent / "reproducibility_manifest.json").exists():
        return
    if get_import_metadata(store, project_id).get("read_only", False):
        # Imported plans are immutable at the service boundary.
        return
    try:
        documents = read_compiled_documents(plan_path.parent)
        verify_compiled_documents(plan_path.parent, documents, read_only=False)
        compiled_flow = documents["flow.json"]
    except (TypeError, ValueError, OSError) as exc:
        raise StaleCompiledPlanError("Compiled plan is unreadable or inconsistent. Compile the Flow again") from exc
    if not flows_match(compiled_flow, flow):
        raise StaleCompiledPlanError("STALE_COMPILED_PLAN: the Flow changed after compilation; compile it again")


def create_snapshot(store: ProjectStore, project_id: str) -> ProjectSnapshot | None:
    """Create an immutable snapshot of the current flow."""
    return store.create_snapshot(project_id)
