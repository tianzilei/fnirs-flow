"""Data paths and saved workspace projections must describe the same data."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from fnirs_flow import application
from fnirs_flow.application import ai_assistance as ai
from fnirs_flow.application import data_use_cases as data
from fnirs_flow.application.models import FlowUpdate
from fnirs_flow.application.project_recommendations import parse_recommendation_decision
from fnirs_flow.application.project_service import ProjectApplicationService
from fnirs_flow.recommendation import service
from tests.test_recommendation_result_integrity import settings


def test_rehydrate_decision():
    assert application.ProjectApplicationService is ProjectApplicationService
    decision = service.build_evidence_decision(**settings(), evidence_ready=False, execution=())
    assert parse_recommendation_decision(decision) is decision
    assert parse_recommendation_decision(decision.model_dump(mode="json")) == decision


def test_workspace_selection(tmp_path):
    store = Mock()
    root = tmp_path / "data"
    resolve = data.resolve_project_data_path
    store.get_project_data_root.return_value = ""
    with pytest.raises(ValueError, match="not configured"):
        resolve(store, "p", "a")
    store.get_project_data_root.return_value = str(root)
    with pytest.raises(FileNotFoundError, match="directory"):
        resolve(store, "p", "a")
    root.mkdir()
    (root / "link").symlink_to(tmp_path)
    (root / ".tmp").mkdir()
    (root / "bids").mkdir()
    (root / "bids" / "nested").mkdir()
    (root / "data.csv").touch()
    assert data._dataset_path(str(root), tmp_path) is None
    with pytest.raises(ValueError, match="inside"):
        resolve(store, "p", "link")
    for name, options in [("missing", {}), ("bids", dict(must_be_file=True)), ("data.csv", dict(must_be_dir=True))]:
        with pytest.raises(FileNotFoundError):
            resolve(store, "p", name, **options)
    assert data.list_project_data_folders(store, "p") == dict(
        parent="", folders=[dict(name="bids", path="bids", has_children=True)]
    )
    store.get.return_value = None
    assert data.list_project_data_folders(store, "p") == {}
    assert data.import_project_participant_table(store, "p", "data.csv") is None
    assert data.load_project_data_workspace(store, "p") is None


def test_workspace_missing_discovery(tmp_path, monkeypatch):
    from fnirs_flow.data import discovery

    store = MagicMock()
    store.get_output_dir.return_value = tmp_path
    store.get_project_data_root.return_value = ""
    store.read_committed_outputs.return_value = None
    assert data.load_project_data_workspace(store, "p") is None
    store.read_committed_outputs.return_value = ({}, {data.DATA_WORKSPACE_FILE: []}, [])
    assert data.load_project_data_workspace(store, "p").discovery is None
    with pytest.raises(ValueError, match="requires"):
        data.discover_project_data(store, "p", "vendor-processed-hb")
    (tmp_path / "compiled").mkdir()
    store.write_transaction.return_value.__enter__.return_value.output_dir = tmp_path
    empty = SimpleNamespace(
        dataset_id="example", runtime_local_root="", model_dump=lambda **kw: dict(dataset_id="example")
    )
    monkeypatch.setattr(discovery, "discover_dataset", lambda *a, **kw: empty)
    result = data.discover_project_data(store, "p", "example")
    assert result.runs == 0 and result.dataset_path is None
    store.bind_dataset.assert_not_called()


def test_discovery_roundtrip_of_frozen_manifest(monkeypatch, tmp_path):
    from fnirs_flow.data import processed_hb_staging
    from fnirs_flow.execution import processed_hb_pipeline

    store = MagicMock()
    folder = tmp_path / "frozen"
    folder.mkdir()
    store.get_output_dir.return_value = tmp_path
    store.get_project_data_root.return_value = str(tmp_path)
    store.write_transaction.return_value.__enter__.return_value.output_dir = tmp_path
    (tmp_path / "compiled").mkdir()
    store.bind_dataset.return_value = "project:p"
    store.get_dataset_binding.return_value = folder
    stage = Mock(return_value=SimpleNamespace(runs=[1, 2]))
    dry = Mock(return_value=dict(records=[dict(discovery_status=s) for s in ["available", "missing"]]))
    monkeypatch.setattr(processed_hb_staging, "stage_processed_hb_inputs", stage)
    monkeypatch.setattr(processed_hb_pipeline, "dry_run_processed_hb", dry)
    dataset = "vendor-processed-hb"
    saved = data.discover_project_data(store, "p", dataset, data_path="frozen")
    stage.assert_called_once_with(folder, tmp_path / "compiled")
    store.read_committed_outputs.return_value = (
        {},
        {"data_manifest.json": dict(dataset_id=dataset, data_branch="vendor_processed_hb", runs=[1, 2])},
        [],
    )
    assert data.load_project_data_workspace(store, "p").discovery == saved
    assert (saved.dataset_path, saved.runs, saved.files) == ("frozen", 2, 1)


def test_no_advice_for_unshareable_inputs(tmp_path, monkeypatch):
    ask = Mock()
    monkeypatch.setattr(ai, "_request_advice", ask)
    for columns, message in [(["name", "email"], "shareable"), (["group"], "grouped")]:
        monkeypatch.setattr(ai, "read_participant_table_columns", Mock(return_value=columns))
        with pytest.raises(ValueError, match=message):
            ai.suggest_participant_mapping(tmp_path, SimpleNamespace(grouping_intent="  "))
    for template, message in [("nonexistent", "catalog"), ("bandpass_filter", "compatible")]:
        with pytest.raises(ValueError, match=message):
            ai.suggest_atom_parameters(SimpleNamespace(template_id=template, current_values={}))
    ask.assert_not_called()


@pytest.mark.parametrize("value", ["x" * 1000001, float("nan"), float("inf")], ids=["oversize", "nan", "inf"])
def test_reject_unserializable_flow(value):
    with pytest.raises(ValueError):
        FlowUpdate(flow={"value": value})
