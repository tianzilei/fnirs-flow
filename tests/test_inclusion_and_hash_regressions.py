"""Inclusion-count and content-addressing regressions."""

from __future__ import annotations

import json

import pytest

from fnirs_flow.exporters.inclusion_audit import InclusionAuditor, SubjectDemographics
from fnirs_flow.history.canonical import compute_object_id
from fnirs_flow.history.errors import HistoryHashMismatch
from fnirs_flow.history.models import DesignObject
from fnirs_flow.history.zip_json_store import ZipJsonHistoryStore


def test_missing_field_count_exact_for_non_integral_fraction():
    auditor = InclusionAuditor()
    subjects = [
        SubjectDemographics(subject_id=f"s{index}", fields={"age": 20 + index, "sex": "male"})
        for index in range(9)
    ]
    subjects.append(SubjectDemographics(subject_id="s9", fields={"sex": "male"}))

    result = auditor.audit(subjects)

    age_risk = next(risk for risk in result.risks if risk.risk_id == "inclusion-missing-age")
    assert "1/10" in age_risk.message
    assert result.subjects_with_missing_fields == 1


def test_put_object_refuses_to_reuse_tampered_content(tmp_path):
    store = ZipJsonHistoryStore(tmp_path)
    obj = DesignObject(flow={"flow_atoms": []}, semantic_flow_hash="h")
    object_id = compute_object_id(obj.model_dump())
    store.put_object(obj, object_id)
    path = store._object_path(object_id)
    path.write_text(json.dumps({"flow": {"flow_atoms": [{"id": "injected"}]}}), encoding="utf-8")

    with pytest.raises(HistoryHashMismatch):
        store.put_object(obj, object_id)
