"""Validate both published schemas and actual serialized model instances."""

import json
from pathlib import Path

import jsonschema

from fnirs_flow.data.processed_hb_models import DataManifest, ProcessedHbRun
from fnirs_flow.flow.schemas import _load_schema
from fnirs_flow.flow.snapshots import ProjectSnapshot
from fnirs_flow.infrastructure.filesystem import is_visible_data_file


def test_public_schemas_match_packaged_versions():
    root = Path(__file__).parents[1] / "schemas"
    for path in root.glob("*.schema.json"):
        if not is_visible_data_file(path, root=root):
            continue
        assert json.loads(path.read_text(encoding="utf-8-sig")) == _load_schema(path.name), path.name


def test_snapshot_and_processed_manifest_round_trip():
    snapshot = ProjectSnapshot(snapshot_id="s", flow={}, revision=1, created_at="2026-01-01T00:00:00Z")
    validator = jsonschema.Draft202012Validator(_load_schema("project_snapshot.schema.json"))
    validator.validate(snapshot.model_dump(mode="json"))
    snapshot.recommendation_rules_version = "v1"
    snapshot.recommendation_decision_id = "d"
    validator.validate(snapshot.model_dump(mode="json"))
    run = ProcessedHbRun(linked_record_id="a", fnirs_record_id="b", record_pair_id="c", signal_uri="record.txt")
    manifest = DataManifest(runs=[run]).model_dump(mode="json")
    validator = jsonschema.Draft202012Validator(_load_schema("processed_hb_manifest.schema.json"))
    validator.validate(manifest)
    for key in ("subject_id", "session_id", "artifact_mask_uri"):
        del manifest["runs"][0][key]
    validator.validate(manifest)
