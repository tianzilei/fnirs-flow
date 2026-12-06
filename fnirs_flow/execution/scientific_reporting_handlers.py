"""Scientific report handlers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fnirs_flow.execution.scientific_inputs import ScientificInputs


def write_report(call: ScientificInputs) -> Any:
    op = call.operation_id
    context = call.context
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    from fnirs_flow.reporting.methods import write_methods_report
    from fnirs_flow.reporting.readiness import RiskItem, write_reporting_checklist, write_risk_register

    destination = context.parameters.get("_outdir") or p.get("outdir")
    if not destination:
        raise ValueError("A report requires a run output directory.")
    directory = Path(destination)
    if op == "risk_register":
        value = inputs.get("validation_results", p.get("validation_results", raw))
        if not isinstance(value, dict) or not isinstance(value.get("risks"), list):
            raise ValueError("The risk register needs a validation result containing a risks list.")
        risks = [RiskItem.model_validate(item) for item in value["risks"]]
        directory.mkdir(parents=True, exist_ok=True)
        return write_risk_register(risks, directory)
    if op == "reporting_checklist":
        qc = inputs.get("qc_report", p.get("qc_report", raw))
        if not isinstance(qc, dict):
            raise ValueError("The reporting checklist requires a QC report.")
        directory.mkdir(parents=True, exist_ok=True)
        from fnirs_flow.execution.artifact_writer import _scientific_json_value
        from fnirs_flow.infrastructure.portability import portable_json_value

        return write_reporting_checklist(directory, qc_summary=portable_json_value(_scientific_json_value(qc)))
    plan = inputs.get("plan", p.get("plan", raw))
    if not isinstance(plan, dict) or not plan.get("flow_id"):
        raise ValueError("A methods report requires a compiled plan with flow_id.")
    return write_methods_report(
        plan, directory, qc_summary=inputs.get("qc_summary", p.get("qc_summary")),
        preprocessing_params=p.get("preprocessing_params"), analysis_params=p.get("analysis_params"),
    )
