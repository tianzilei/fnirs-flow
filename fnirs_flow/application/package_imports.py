"""Project-level imports and relinking of portable analysis packages."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fnirs_flow.application.package_use_cases import load_flow_from_compiled_package
from fnirs_flow.exporters.package_importer import fork_package, import_package, relink_package_data
from fnirs_flow.infrastructure.filesystem import remove_macos_metadata_paths
from fnirs_flow.infrastructure.project_store import ProjectStore


def import_project_package(
    store: ProjectStore, project_id: str, package: Path, *, data_root: str | None = None,
) -> dict[str, Any]:
    committed_outputs = store.get_committed_output_dir(project_id)
    with store.write_transaction(project_id, "flow_saved") as transaction:
        outdir = transaction.output_dir
        compiled = outdir / "compiled"
        # The previous revision is retained by the store. Replace only the
        # transaction's staging tree, including any results of the old Flow.
        if outdir.exists():
            remove_macos_metadata_paths(outdir)
            shutil.rmtree(outdir)
        result = import_package(package, outdir, relink_data=data_root is not None, data_root=data_root,
                                project_layout=True, persist_binding=False)
        try:
            flow = load_flow_from_compiled_package(compiled)
            if not (compiled / "flow.json").exists():
                (compiled / "flow.json").write_text(json.dumps(flow, indent=2), encoding="utf-8")
        except FileNotFoundError as exc:
            raise ValueError("The package must include its Flow or both the plan and execution DAG.") from exc
        dataset_id = ""
        if result["relinked"]:
            manifest = json.loads((compiled / "data_manifest.json").read_text(encoding="utf-8"))
            dataset_id = str(manifest.get("dataset_id", ""))
        store.update_flow(project_id, flow, allow_read_only=True)
        transaction.commit()
        if data_root is not None and dataset_id:
            store.bind_dataset(dataset_id, Path(data_root).expanduser().resolve(), project_id=project_id)

    return {**result, "output_dir": str(committed_outputs), "compiled_dir": str(committed_outputs / "compiled")}


def fork_imported_project(store: ProjectStore, project_id: str, fork_name: str) -> dict[str, Any] | None:
    if store.get(project_id) is None:
        return None
    with TemporaryDirectory(prefix="fnirs-fork-") as directory:
        copied = Path(directory) / "fork"
        with store.write_transaction(project_id, "fork_source") as source:
            result = fork_package(source.output_dir, copied, unfork=True)
            compiled = copied / "compiled"
            flow = load_flow_from_compiled_package(compiled)
            if not (compiled / "flow.json").exists():
                (compiled / "flow.json").write_text(json.dumps(flow, indent=2), encoding="utf-8")
            manifest = compiled / "data_manifest.json"
            dataset_id = ""
            binding = None
            if manifest.is_file():
                dataset_id = str(json.loads(manifest.read_text(encoding="utf-8")).get("dataset_id") or "")
                if dataset_id:
                    binding = store.get_dataset_binding(dataset_id, project_id=project_id)

        fork = store.create(fork_name or f"{project_id}_fork", f"Forked from {project_id}")
        with store.write_transaction(fork.id, "flow_saved") as transaction:
            shutil.copytree(copied, transaction.output_dir, dirs_exist_ok=True)
            store.update_flow(fork.id, flow)
            transaction.commit()
            if binding is not None:
                store.bind_dataset(dataset_id, binding, project_id=fork.id)
    return {**result, "fork_project_id": fork.id, "fork_dir": str(store.get_committed_output_dir(fork.id))}


def relink_project_package(store: ProjectStore, project_id: str, root: Path) -> str:
    with store.write_transaction(project_id, "project_state_updated") as transaction:
        result = relink_package_data(transaction.output_dir, root, persist_binding=False)
        if result["missing_paths"]:
            raise ValueError(f"Missing package input: {result['missing_paths'][0]}")
        manifest = json.loads(Path(result["manifest_path"]).read_text(encoding="utf-8"))
        dataset_id = str(manifest.get("dataset_id") or "dataset")
        store.update_state(project_id, relinked_dataset_id=dataset_id, relinked_data_uri=f"external-data://{dataset_id}/")
        transaction.commit()
        store.bind_dataset(dataset_id, root, project_id=project_id)
        return dataset_id
