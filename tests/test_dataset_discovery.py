"""Tests for dataset registry, discovery, and manifest."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from fnirs_flow.data.discovery import discover_dataset
from fnirs_flow.data.manifest import DataFile, DataManifest, DataSource, SubjectSessionRun
from fnirs_flow.data.registry import BUILTIN_DATASETS, DatasetEntry, DatasetRegistry

pytestmark = pytest.mark.core


class TestDatasetRegistry:
    def test_builtin_datasets_exist(self):
        assert "mne-fnirs-motor" in BUILTIN_DATASETS
        assert "bids-nirs-tapping" in BUILTIN_DATASETS

    def test_registry_get(self):
        reg = DatasetRegistry()
        entry = reg.get("mne-fnirs-motor")
        assert entry is not None
        assert entry.dataset_id == "mne-fnirs-motor"

    def test_registry_list(self):
        reg = DatasetRegistry()
        ids = reg.list_ids()
        assert "mne-fnirs-motor" in ids

    def test_registry_register_custom(self):
        reg = DatasetRegistry()
        custom = DatasetEntry(
            dataset_id="custom-ds",
            name="Custom",
            source_kind="snirf_file",
        )
        reg.register(custom)
        assert reg.get("custom-ds") is not None

    def test_registry_unknown_returns_none(self):
        reg = DatasetRegistry()
        assert reg.get("nonexistent") is None


class TestDataManifest:
    def test_create_manifest(self):
        m = DataManifest(
            dataset_id="test",
            source=DataSource(kind="mne_nirs_dataset"),
            files=[DataFile(path="sub-01_task-motor.snirf", role="raw_snirf")],
        )
        assert m.dataset_id == "test"
        assert len(m.files) == 1

    def test_manifest_roundtrip(self):
        m = DataManifest(
            dataset_id="test",
            subject_session_runs=[
                SubjectSessionRun(subject="01", session="01", run="01", path="/data/f.snirf"),
            ],
        )
        d = m.model_dump()
        restored = DataManifest.model_validate(d)
        assert restored.dataset_id == "test"
        assert len(restored.subject_session_runs) == 1


class TestDiscovery:
    def test_discover_unknown_raises(self, tmp_path):
        try:
            discover_dataset("nonexistent", tmp_path)
            assert False, "Should have raised ValueError"
        except ValueError as e:
            assert "nonexistent" in str(e)

    def test_discover_creates_manifest(self, tmp_path, mne_motor_recording):
        manifest = discover_dataset("mne-fnirs-motor", tmp_path)
        assert manifest.dataset_id == "mne-fnirs-motor"
        assert [file.path for file in manifest.files] == [mne_motor_recording.name]
        # data_manifest.json is now written to compiled/ subdirectory
        assert (tmp_path / "compiled" / "data_manifest.json").exists()
        assert (tmp_path / "compiled" / "run_table.csv").exists()

    def test_discover_binds_each_acquisition_to_its_events(self, tmp_path):
        root = tmp_path / "dataset"
        nirs = root / "sub-01" / "nirs"
        nirs.mkdir(parents=True)
        for acquisition in ("a", "b"):
            stem = f"sub-01_task-tapping_acq-{acquisition}_run-01"
            (nirs / f"{stem}_nirs.snirf").touch()
            (nirs / f"{stem}_events.tsv").touch()

        manifest = discover_dataset("fixture", tmp_path / "project", local_root=root)

        assert len(manifest.subject_session_runs) == 2
        for recording in manifest.subject_session_runs:
            expected = recording.relative_path.removesuffix("_nirs.snirf") + "_events.tsv"
            assert recording.events_path == expected
            assert recording.events_uri == f"external-data://fixture/{expected}"

    def test_discover_inherits_events_from_the_nearest_ancestor(self, tmp_path):
        root = tmp_path / "dataset"
        nirs = root / "sub-01" / "ses-01" / "nirs"
        nirs.mkdir(parents=True)
        (nirs / "sub-01_ses-01_task-tapping_nirs.snirf").touch()
        (root / "task-tapping_events.tsv").touch()
        (root / "sub-01" / "sub-01_task-tapping_events.tsv").touch()
        func = nirs.with_name("func")
        func.mkdir()
        (func / "sub-01_ses-01_task-tapping_events.tsv").touch()

        manifest = discover_dataset("fixture", tmp_path / "project", local_root=root)

        assert manifest.subject_session_runs[0].events_path == "sub-01/sub-01_task-tapping_events.tsv"

    def test_discover_rejects_multiple_applicable_events_at_one_level(self, tmp_path):
        root = tmp_path / "dataset"
        nirs = root / "sub-01" / "nirs"
        nirs.mkdir(parents=True)
        (nirs / "sub-01_task-tapping_acq-a_nirs.snirf").touch()
        (nirs / "sub-01_task-tapping_acq-a_events.tsv").touch()
        (nirs / "sub-01_task-tapping_events.tsv").touch()

        with pytest.raises(ValueError, match="Ambiguous BIDS events for .*acq-a_nirs.snirf"):
            discover_dataset("fixture", tmp_path / "project", local_root=root)

    def test_builtin_tapping_folder_is_relative_to_the_checkout(self, tmp_path):
        expected = Path(__file__).resolve().parents[1] / BUILTIN_DATASETS["bids-nirs-tapping"].folder_name
        manifest = discover_dataset("bids-nirs-tapping", tmp_path)
        assert Path(manifest.runtime_local_root) == expected.resolve()
        assert manifest.local_root == ""

    def test_discover_local_bids_nirs_tapping(self, tmp_path):
        default = Path(__file__).resolve().parents[1] / BUILTIN_DATASETS["bids-nirs-tapping"].folder_name
        dataset_root = Path(os.environ.get("FNIRS_RESEARCH_TAPPING_DIR", default))
        if not dataset_root.is_dir():
            if os.environ.get("FNIRS_REQUIRE_REAL_DATA") == "1":
                pytest.fail(f"Missing BIDS-NIRS-Tapping dataset: {dataset_root}")
            pytest.skip("Private BIDS-NIRS-Tapping sample dataset is not included in the public release")
        manifest = discover_dataset("bids-nirs-tapping", tmp_path, local_root=dataset_root)
        assert Path(manifest.runtime_local_root) == dataset_root.resolve()
        assert manifest.dataset_id == "bids-nirs-tapping"
        assert len([f for f in manifest.files if f.role == "raw_snirf"]) == 5
        assert len(manifest.subject_session_runs) == 5
        first = manifest.subject_session_runs[0]
        assert first.subject == "01"
        assert first.task == "tapping"
        assert first.relative_path.endswith("_nirs.snirf")
        assert first.size_bytes > 0
        assert first.modified_at
        assert len(manifest.metadata_tables) == 1
        assert manifest.metadata_tables[0].path.endswith("participants.tsv")
        assert manifest.metadata_tables[0].size_bytes > 0
        assert manifest.metadata_tables[0].modified_at
        # data_manifest.json is now written to compiled/ subdirectory
        assert (tmp_path / "compiled" / "data_manifest.json").exists()
        assert (tmp_path / "compiled" / "run_table.csv").exists()
        assert (tmp_path / "compiled" / "participant_table_manifest.json").exists()
