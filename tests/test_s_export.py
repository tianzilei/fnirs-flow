"""Receipts describe exactly the frozen plan and inputs in the exported artifact."""

import importlib.metadata as metadata
import json
import sys
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from fnirs_flow.exporters import (
    package_exporter as exp,
)
from fnirs_flow.exporters import (
    package_importer as imp,
)
from fnirs_flow.exporters import (
    package_verifier as verify,
)
from fnirs_flow.exporters import (
    reproducibility as repro,
)
from tests.test_package_export_integrity import compiled, write  # noqa: F401


def test_unresolvable_data_has_no_portable_path(tmp_path, monkeypatch):
    for fn in (exp._portable_relative_path, imp._relative_data_path):
        assert not fn("external-data://study/../raw", tmp_path)
        assert not fn(str(tmp_path / "elsewhere" / "signal"), tmp_path / "expected")
    monkeypatch.setattr(Path, "resolve", Mock(side_effect=OSError("gone")))
    assert not imp._validate_zip_path("plan.json", tmp_path)


def test_member_integrity_distinguishes_missing_and_malformed(tmp_path):
    with ZipFile(tmp_path / "bad.zip", "w") as archive:
        archive.writestr("signals.json", "{")
        with pytest.raises(ValueError, match="signals.json is not valid JSON"):
            imp._validate_json_members(archive)
        assert verify._compute_file_hash(archive, "absent.json") == ""


def test_incomplete_environment_is_not_an_installed_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(metadata, "distributions", Mock(side_effect=OSError("unreadable")))
    for name in ("mne", "mne_nirs"):
        monkeypatch.setitem(sys.modules, name, None)
    record = repro.write_reproducibility_package({"id": "flow"}, {"id": "plan"}, tmp_path, [{"count": 4}])
    data = json.loads(record.read_text())
    env = json.loads((tmp_path / "environment.json").read_text())
    assert data["processing_log"] == [{"count": 4}] and data["environment"] == env
    assert env["package_discovery_incomplete"] and env["mne_version"] == env["mne_nirs_version"] == "not installed"


@pytest.mark.parametrize(
    "name,contents,reason",
    [
        (
            "data_manifest.json",
            dict(
                data_branch="vendor_processed_hb",
                runs=[dict(analysis_included=True, fnirs_record_id="study", window_set_uri="gone.json")],
            ),
            "Cannot freeze.*study",
        ),
        (
            "derivatives/feature_freeze_manifest_2.json",
            dict(freeze_identity_sha256="a" * 64, command="/Users/example/data"),
            "Incomplete feature freeze",
        ),
        ("derivatives/bad.json", "{", "invalid-json|valid JSON"),
    ],
)
def test_incomplete_review_must_not_replace_an_export(compiled, tmp_path, name, contents, reason):  # noqa: F811
    write(compiled, name, contents)
    target = tmp_path / "analysis.zip"
    target.write_bytes(b"previous")
    with pytest.raises(ValueError, match=reason):
        exp.export_package(compiled, target)
    assert target.read_bytes() == b"previous"


def test_relink_receipt_uses_the_selected_plan(compiled, tmp_path):  # noqa: F811
    def plan(backend):
        return dict(method_atoms=[dict(backend_id=backend, operation="filter")])

    write(compiled, "plan.json", plan("obsolete"))
    write(compiled, "compiled/plan.json", plan("actual"))
    write(compiled, "logs/artifact_manifest.json", {})
    write(compiled, "flow.json", dict(flow_atoms=[dict(metadata=dict(ai_parameter_sources={"alpha": {}}))]))
    with ZipFile(exp.export_package(compiled, tmp_path / "project.zip")) as archive:
        assert json.loads(archive.read("plan.json")) == plan("actual")
        receipt = json.loads(archive.read("RELINK_INSTRUCTIONS.json"))
        assert not receipt.get("ai_parameter_sources")
        assert list(receipt["backends"]) == ["actual"]


def test_non_object_plan_cannot_describe_a_backend(compiled, tmp_path):  # noqa: F811
    write(compiled, "plan.json", [])
    with pytest.raises(ValueError, match="plan.json must be a JSON object"):
        exp.export_package(compiled, tmp_path / "project.zip")


def test_unpublished_flow_cannot_supply_assistance_metadata(compiled, tmp_path):  # noqa: F811
    write(compiled, "flow.json", {"flow_atoms": []})
    write(compiled, "compiled/flow.json", dict(metadata={"ai_generation": {"generation_source": "external_model"}}))
    with ZipFile(exp.export_package(compiled, tmp_path / "project.zip")) as archive:
        assert json.loads(archive.read("flow.json")) == {"flow_atoms": []}
        assert not json.loads(archive.read("RELINK_INSTRUCTIONS.json")).get("ai_assisted")
