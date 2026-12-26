"""Block releases with incomplete, cross-run or invalid analytical evidence."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from fnirs_flow.evidence.contracts import EvidenceClaim, EvidenceQAReport, EvidenceSnapshotManifest, SourceLocator
from fnirs_flow.execution.processed_hb_acceptance import build_processed_hb_acceptance_report


@pytest.mark.parametrize("zip_file", [False, True])
def test_unready_export(tmp_path, zip_file):
    folder = tmp_path / "compiled/derivatives/processed_hb_first_level"
    folder.mkdir(parents=True)
    (folder / "exclusion_manifest.csv").write_text("model_id,chromophore\nA,hbo\nB,\n")
    (folder / "first_level_glm_estimates.csv").write_text(
        "record_pair_id,model_id,chromophore,calculation_status,qc_status\nx,A,hbo,failed,fail\n"
    )
    path = None
    if zip_file:
        path = tmp_path / "demo.zip"
        with ZipFile(path, "w") as z:
            z.writestr("file.json", '{"path":"/home/demo/record"}')
            z.writestr("raw_RE.TXT", "example")
            z.writestr("table.csv", "x,y\n1,2")
    report = build_processed_hb_acceptance_report(tmp_path, package_path=path)
    assert not report["release_ready"] and not report["checks"]["portable_raw_data_free_package"]
    assert report["per_estimand"] == {"A:hbo": {"failed": 1}}
    assert {x["reason_code"] for x in report["blocked"]} == {
        "EXTERNAL_FROZEN_INPUTS_MISSING",
        "UNFROZEN_CONFIRMATORY_THRESHOLDS",
    }
    if path:
        assert report["package_audit"]["absolute_path_records"] == ["file.json"]
        assert report["package_audit"]["raw_signal_members"] == ["raw_RE.TXT"]


@pytest.mark.parametrize(
    "validator",
    [
        SourceLocator.validate_sha256,
        EvidenceQAReport.validate_input_sha256,
        EvidenceSnapshotManifest.validate_sha256,
        EvidenceSnapshotManifest.validate_manifest_sha256,
    ],
)
def test_recorded_digests(validator):
    with pytest.raises(ValueError):
        validator("g" * 64)
    assert validator("a" * 64) == "a" * 64


def test_lineage_report():
    with pytest.raises(ValueError, match="automated"):
        EvidenceClaim.model_construct(automated=True).validate_automated_lineage()
    report = EvidenceQAReport(
        schema_version="1",
        rules_version="1",
        input_sha256="a" * 64,
        event_count=2,
        object_counts={"claims": 1},
        errors=("missing",),
        warnings=("review",),
        migration_counts={"old": 1},
    )
    text = report.to_markdown()
    assert not report.passed and all(key in text for key in ["missing", "review", "old: 1", "fail"])


def test_readiness_binds_slot(monkeypatch):
    from fnirs_flow.api.routers import evidence_automation as e

    slot = NS(slot_id="id", model_dump=Mock(return_value=dict(state="unreviewed")))
    monkeypatch.setattr(e, "audit_library", lambda library: NS(slots=[slot], audit_version="v1"))
    with pytest.raises(e.HTTPException) as failure:
        asyncio.run(e.readiness("missing"))
    assert failure.value.status_code == 404
    assert asyncio.run(e.readiness("id")) == dict(slot_id="id", readiness=dict(state="unreviewed"), audit_version="v1")
