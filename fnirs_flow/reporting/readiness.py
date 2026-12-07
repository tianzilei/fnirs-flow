"""Risk register and checklist documents shared by compilation and execution."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RiskItem(BaseModel):
    risk_id: str
    rule_id: str = ""
    code: str = Field(
        default="",
        description="Typed error code for filtering",
    )
    severity: str = Field(pattern="^(low|medium|high|fatal)$")
    domain: str = Field(
        pattern=(
            "^(schema|graph|adapter|security|qc|design|analysis|reproducibility|reporting|harmonization|multi_site)$"
        )
    )
    affected_object: str = ""
    subject: str = ""
    session: str = ""
    run: str = ""
    message: str
    rationale: str = ""
    suggested_action: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    status: str = Field(default="open", pattern="^(open|acknowledged|resolved|ignored)$")


class ReadinessCheck(BaseModel):
    name: str
    status: str = Field(pattern="^(pass|warn|fail|skip)$")
    message: str = ""


class ReadinessResult(BaseModel):
    status: str = Field(pattern="^(Ready|Needs Attention|Blocked)$")
    checks: list[ReadinessCheck] = Field(default_factory=list)


def write_risk_register(risks: list[RiskItem], outdir: Path) -> Path:
    """Write risk_register.json with atom-level affected objects."""
    data = {
        "schema_version": "0.2.0",
        "risks": [r.model_dump() for r in risks],
        "risk_count": len(risks),
        "atom_risks": [r.model_dump() for r in risks if r.affected_object and r.affected_object.startswith("atom:")],
    }
    path = outdir / "risk_register.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def write_reporting_checklist(outdir: Path, *, qc_summary: dict | None = None) -> Path:
    """Write reporting_checklist.json."""
    data: dict[str, Any] = {
        "schema_version": "0.2.0",
        "required_sections": [
            "dataset_description",
            "acquisition_parameters",
            "preprocessing_pipeline",
            "qc_summary",
            "analysis_model",
            "results_summary",
            "reproducibility_manifest",
        ],
    }
    if qc_summary is not None:
        data["qc_summary"] = qc_summary
    path = outdir / "reporting_checklist.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path
