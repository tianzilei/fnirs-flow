"""Read the modeled event vocabulary from project-local BIDS-NIRS recordings."""

from collections import Counter
from pathlib import Path

from fnirs_flow.application.data_use_cases import load_data_manifest
from fnirs_flow.application.models import AITaskEventCoverage, AITaskEventLabel
from fnirs_flow.data.discovery import inspect_local_bids_nirs
from fnirs_flow.data.native import NATIVE_ROLES
from fnirs_flow.data.registry import DatasetEntry
from fnirs_flow.execution.task_inputs import parse_task_events
from fnirs_flow.infrastructure.project_store import ProjectStore


def read_task_event_coverage(store: ProjectStore, project_id: str) -> AITaskEventCoverage:
    manifest = load_data_manifest(store.get_output_dir(project_id) / "compiled") or {}
    dataset_id = str(manifest.get("dataset_id") or "project-local-data")
    binding = store.get_dataset_binding(dataset_id, project_id=project_id, legacy_fallback=False)
    folder = binding or store.get_project_data_root(project_id)
    if not folder:
        return AITaskEventCoverage(recordings=0, labels=[], unreadable_recordings=0)

    root = Path(folder).expanduser().resolve()
    entry = DatasetEntry(dataset_id=dataset_id, name="Project data", source_kind="local_bids_nirs")
    data = inspect_local_bids_nirs(entry, local_root_override=root, include_participant_metadata=False)
    recordings = [run for run in data.subject_session_runs
                  if run.source_file_role in {"raw_snirf", *NATIVE_ROLES.values()}]
    label_counts: Counter[str] = Counter()
    unreadable = 0
    for run in recordings:
        table = (root / run.events_path).resolve()
        if not run.events_path or not table.is_relative_to(root) or not table.is_file():
            unreadable += 1
            continue
        try:
            # Only the label mapping is needed. No SNIRF signal is opened.
            _, labels = parse_task_events(str(table), 1.0, strict=True)
        except (OSError, UnicodeError, ValueError, OverflowError, RuntimeError):
            unreadable += 1
        else:
            label_counts.update(labels.keys())

    return AITaskEventCoverage(
        recordings=len(recordings),
        labels=[AITaskEventLabel(name=name, recordings=count) for name, count in sorted(label_counts.items())],
        unreadable_recordings=unreadable,
    )
