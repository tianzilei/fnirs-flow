"""Copy typed derivatives from the current attempt and publish their lineage atomically."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fnirs_flow.execution.artifact_writer import path_artifact_summary
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.execution.models import AtomExecutionResult, RunExecutionResult
from fnirs_flow.flow.data_export_contract import ExportType, export_type
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.uri import ProjectURI


def execute_data_exports(
    dag: dict[str, Any],
    outdir: Path,
    attempt_id: str,
    run_results: list[RunExecutionResult],
    group_results: list[AtomExecutionResult],
    check_cancelled: Callable[[], None],
) -> list[AtomExecutionResult]:
    atoms = {atom["atom_id"]: atom for atom in execution_atoms(dag)}
    results = []
    for atom in atoms.values():
        if atom.get("operation") != "data_export" or atom.get("execution_scope") != "project":
            continue
        check_cancelled()
        atom_id = atom["atom_id"]
        result = AtomExecutionResult(atom_id=atom_id, status="running", evidence_refs=atom.get("evidence_refs", []))
        parameters = atom.get("parameters", {})
        result.provenance = {
            "operation": "data_export",
            "execution_scope": "project",
            "backend_id": "core",
            "template_id": atom.get("template_id"),
            "template_definition_sha256": atom.get("template_definition_sha256"),
            "compiled_parameters_sha256": canonical_json_sha256(parameters),
        }
        try:
            kind = export_type(parameters.get("artifact_type"))
            edges = [edge for edge in dag.get("edges", []) if edge.get("target") == atom_id]
            if len(edges) != 1 or edges[0].get("target_handle") != "input_data":
                raise ValueError("DATA_EXPORT_INPUT_REQUIRED: exactly one typed producer is required.")
            edge = edges[0]
            source = atoms.get(edge.get("source"), {})
            if source.get("operation") != kind.producer_operation or not kind.accepts_port(
                edge.get("source_handle", "")
            ):
                raise ValueError(
                    "DATA_EXPORT_INPUT_TYPE_MISMATCH: source operation or port does not match artifact_type."
                )
            source_id = source["atom_id"]
            result.provenance["predecessor_atom_ids"] = [source_id]
            if parameters["artifact_type"] == "group_summary_csv" and any(
                run.status != "completed" for run in run_results
            ):
                raise ValueError("DATA_EXPORT_INCOMPLETE_RUNS: group summary export requires all selected runs.")
            sources = _select_sources(source_id, source["execution_scope"], kind, run_results, group_results)
            manifest = {
                "schema_version": "1.0.0",
                "attempt_id": attempt_id,
                "flow_id": dag.get("flow_id"),
                "artifact_type": parameters["artifact_type"],
                "recordings": {run.run_id: run.status for run in run_results},
                "exporter": {"atom_id": atom_id, **result.provenance},
                "producer": {
                    "atom_id": source_id,
                    "operation": kind.producer_operation,
                    "execution_scope": source["execution_scope"],
                    "output_port": edge["source_handle"],
                    "template_id": source.get("template_id"),
                    "template_definition_sha256": source.get("template_definition_sha256"),
                    "compiled_parameters_sha256": canonical_json_sha256(source.get("parameters", {})),
                },
                "files": [
                    {
                        "name": f"{number:04d}{kind.suffix}",
                        "run_id": run_id,
                        "source_artifact_id": item["artifact_id"],
                        "source_artifact_type": item["type"],
                        "source_uri": item["uri"],
                        "sha256": item["checksum"],
                    }
                    for number, (run_id, item) in enumerate(sources, start=1)
                ],
            }
            result.artifacts = _publish_export(outdir, atom_id, manifest, check_cancelled)
            result.output_handles = {
                "output_data": [item["uri"] for item in result.artifacts if item["type"] == "ExportedFile"],
                "manifest": next(item["uri"] for item in result.artifacts if item["type"] == "DataExportManifest"),
            }
            result.status = "completed"
        except (OSError, ValueError) as exc:
            result.status = "failed"
            result.error = str(exc)
            code = str(exc).partition(":")[0]
            result.error_code = code if code.startswith("DATA_EXPORT_") else "PROJECT_DATA_EXPORT_FAILED"
        results.append(result)
    return results


def _select_sources(
    source_id: str,
    scope: str,
    kind: ExportType,
    run_results: list[RunExecutionResult],
    group_results: list[AtomExecutionResult],
) -> list[tuple[str, dict[str, Any]]]:
    if scope == "group":
        contexts = [("group", group_results)]
    elif scope == "run":
        if not run_results or any(run.status != "completed" for run in run_results):
            raise ValueError("DATA_EXPORT_INCOMPLETE_RUNS: every selected run must complete before export.")
        contexts = [(run.run_id, run.atom_results) for run in run_results]
    else:
        raise ValueError("DATA_EXPORT_INPUT_TYPE_MISMATCH: expected a run or group producer.")
    sources = []
    for run_id, atoms in contexts:
        receipts = [item for item in atoms if item.atom_id == source_id]
        if len(receipts) != 1 or receipts[0].status != "completed":
            raise ValueError(f"DATA_EXPORT_SOURCE_UNAVAILABLE: {source_id} did not complete for {run_id}.")
        matches = [
            item
            for item in receipts[0].artifacts
            if item.get("type") == kind.artifact_type
            and item.get("atom_id") == source_id
            and Path(item.get("relative_path", "")).suffix == kind.suffix
            and (not kind.filename or Path(item["relative_path"]).name == kind.filename)
        ]
        if len(matches) != 1 or matches[0].get("source_atom_ids") != [source_id]:
            raise ValueError(f"DATA_EXPORT_ARTIFACT_AMBIGUOUS: expected one attributable derivative for {run_id}.")
        item = matches[0]
        if not all(item.get(key) for key in ("artifact_id", "uri", "checksum")):
            raise ValueError(f"DATA_EXPORT_SOURCE_UNAVAILABLE: incomplete artifact receipt for {run_id}.")
        sources.append((run_id, item))
    return sorted(sources, key=lambda source: source[0])


def _artifact_source(outdir: Path, uri: str) -> Path:
    location = ProjectURI(uri)
    if location.scheme != "project" or location.path.parts[:2] != ("outputs", "derivatives"):
        raise ValueError("DATA_EXPORT_SOURCE_INVALID: expected a registered project derivative.")
    root = outdir.resolve()
    path = root.joinpath(*location.path.parts[1:])
    if path.resolve() != path or not path.is_file():
        raise ValueError(
            "DATA_EXPORT_SOURCE_INVALID: source must be a regular file under the attempt output directory."
        )
    return path


def _publish_export(
    outdir: Path,
    atom_id: str,
    manifest: dict[str, Any],
    check_cancelled: Callable[[], None],
) -> list[dict[str, Any]]:
    root = outdir.resolve() / "derivatives" / "exports"
    if root.resolve() != root:
        raise ValueError("DATA_EXPORT_DESTINATION_INVALID: use the attempt's derivative directory.")
    root.mkdir(parents=True, exist_ok=True)
    export_id = canonical_json_sha256(manifest)
    destination = root / export_id
    manifest_name = "manifest.json"
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    expected = {item["name"]: ("ExportedFile", item["sha256"]) for item in manifest["files"]}
    expected[manifest_name] = ("DataExportManifest", hashlib.sha256(manifest_bytes).hexdigest())
    with TemporaryDirectory(prefix=".export-", dir=root) as temporary:
        staged = Path(temporary) / "result"
        staged.mkdir()
        for item in manifest["files"]:
            check_cancelled()
            source = _artifact_source(outdir, item["source_uri"])
            copy = staged / item["name"]
            shutil.copyfile(source, copy)
            if sha256_file(copy) != item["sha256"]:
                raise ValueError("DATA_EXPORT_CHECKSUM_MISMATCH: source bytes differ from the attempt receipt.")
        (staged / manifest_name).write_bytes(manifest_bytes)
        # Build the receipts from verified staged bytes before publishing the directory.
        if destination.is_symlink():
            raise ValueError("DATA_EXPORT_DESTINATION_INVALID: the export directory is a symbolic link.")
        artifacts = [
            path_artifact_summary(
                destination / name,
                outdir,
                artifact_type=artifact_type,
                artifact_id=f"data-export-{export_id}-{name}",
                atom_id=atom_id,
                step_id="data_export",
                verified_sha256=digest,
            )
            for name, (artifact_type, digest) in expected.items()
        ]
        check_cancelled()
        try:
            staged.rename(destination)
        except OSError:
            if not destination.is_dir() or destination.is_symlink():
                raise
            if {file.name for file in destination.iterdir()} != expected.keys() or any(
                (file := destination / name).is_symlink() or not file.is_file() or sha256_file(file) != digest
                for name, (_, digest) in expected.items()
            ):
                raise ValueError("DATA_EXPORT_CHECKSUM_MISMATCH: existing export differs from the attempt receipt.")
    return artifacts


def execute_project_report_atoms(
    dag: dict[str, Any],
    compiled_dir: Path,
    outdir: Path,
    attempt_id: str,
    runs: list[RunExecutionResult],
    check_cancelled: Callable[[], None],
    methods: dict[str, Any] | None = None,
) -> list[AtomExecutionResult]:
    """Run each declared project report or package exporter once."""
    from fnirs_flow.exporters.package_exporter import export_package
    from fnirs_flow.exporters.reportlets import generate_project_report

    results = []
    for atom in execution_atoms(dag):
        operation = atom.get("operation") or atom.get("atom_type")
        if atom.get("execution_scope") != "project" or operation == "data_export":
            continue
        atom_id = str(atom["atom_id"])
        check_cancelled()
        result = AtomExecutionResult(atom_id=atom_id, status="running")
        result.provenance = {"operation": operation, "execution_scope": "project", "backend_id": "core"}
        try:
            parameters = atom.get("parameters", {})
            if not isinstance(parameters, dict):
                raise ValueError("Project Atom parameters must be a mapping.")
            if operation == "project_report":
                risk_path = compiled_dir / "risk_register.json"
                risk_register = json.loads(risk_path.read_text(encoding="utf-8")) if risk_path.is_file() else {}
                if not isinstance(risk_register, dict) or not isinstance(risk_register.get("risks", []), list):
                    raise ValueError("Project report requires an object containing a list of risks.")
                risks = [item for item in risk_register.get("risks", []) if isinstance(item, dict)]
                directory = outdir / "derivatives" / "reports"
                report = generate_project_report([run.model_dump(mode="json") for run in runs], risks, directory)
                paths = [(report, "ProjectReportMarkdown"), (directory / "project_report.json", "ProjectReportJson")]
            elif operation == "package_export":
                directory = outdir / "export"
                directory.mkdir(parents=True, exist_ok=True)
                token = hashlib.sha256(f"{attempt_id}:{atom_id}".encode()).hexdigest()[:16]
                name = str(parameters.get("package_path") or parameters.get("path") or f"{token}_package.fnirsflow.zip")
                if Path(name).name != name or "\\" in name or not name.endswith(".fnirsflow.zip"):
                    raise ValueError("Package export requires a .fnirsflow.zip filename in the attempt export folder.")
                path = directory / name
                profile = str(parameters.get("profile_id") or parameters.get("profile") or "reproducibility_package")
                # The previous run's logs may still be in outdir until this stage finishes.
                with TemporaryDirectory(prefix="fnirs-package-source-") as staging:
                    source = Path(staging)
                    shutil.copytree(compiled_dir, source / "compiled", symlinks=True,
                                    ignore=shutil.ignore_patterns("logs", "derivatives", "attempts", "export"))
                    if (outdir / "derivatives").is_dir():
                        shutil.copytree(outdir / "derivatives", source / "derivatives", symlinks=True)
                    if methods:
                        (source / "logs").mkdir()
                        (source / "logs/execution_summary.json").write_text(
                            json.dumps({"attempt_id": attempt_id, "methods": methods}), encoding="utf-8",
                        )
                    export_package(source, path, profile_id=profile)
                paths = [(path, "PackageArchive")]
            else:
                raise ValueError(f"UNSUPPORTED_EXECUTION_SCOPE: no project handler for {operation}")
            check_cancelled()
            result.artifacts = [
                path_artifact_summary(
                    path, outdir, artifact_type=kind, artifact_id=f"{attempt_id}-{atom_id}-{path.name}",
                    atom_id=atom_id, step_id=str(operation),
                )
                for path, kind in paths
            ]
            result.output_handles = {"artifacts": [item["uri"] for item in result.artifacts]}
            result.status = "completed"
        except (OSError, TypeError, ValueError) as exc:
            result.status = "failed"
            result.error = str(exc)
            result.error_code = "PROJECT_EXECUTION_VALIDATION_ERROR"
        results.append(result)
    return results
