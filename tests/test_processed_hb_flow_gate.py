import json
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.processed_hb_preflight import check_frozen_preset
from fnirs_flow.flow.schemas import validate_flow_dict
from fnirs_flow.validation.api import validate_flow


def _example():
    return json.loads((Path(__file__).parents[1] / "configs/vendor_processed_hb_flow.json").read_text())


@pytest.mark.parametrize("limit", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_limits_cannot_disable_confirmatory_checks(limit):
    with pytest.raises(ValueError, match=r"design_gates\.condition_number_max"):
        check_frozen_preset({"design_gates": {"condition_number_max": limit}})


def test_processed_hb_core_compiles_without_optional_extensions(tmp_path):
    flow = _example()
    flow["flow_atoms"] = flow["flow_atoms"][:8]
    assert not validate_flow_dict(flow)
    compile_flow(flow, tmp_path)
    flow["flow_atoms"].append(_example()["flow_atoms"][8])
    assert any("missing required operations" in err for err in validate_flow_dict(flow))


def test_processed_hb_rejects_raw_intensity_operations():
    flow = {
        "schema_version": "0.4.0",
        "flow_id": "x",
        "data_semantics": {
            "branch": "vendor_processed_hb",
            "signal_level": "haemoglobin_vendor_processed",
            "absolute_unit_verified": False,
        },
        "solver": {"requested": "ar1", "fallback_policy": "forbid", "confirmatory": True},
        "flow_atoms": [
            {
                "id": "od",
                "atom_type": "optical_density",
                "operation": "optical_density",
                "category": "preprocessing",
                "position": {"x": 0, "y": 0},
            }
        ],
        "edges": [],
    }
    assert any("cannot use raw-intensity" in error for error in validate_flow_dict(flow))


def test_confirmatory_processed_hb_rejects_unfrozen_contract():
    flow = {
        "schema_version": "0.4.0",
        "flow_id": "x",
        "edges": [],
        "data_semantics": {
            "branch": "vendor_processed_hb",
            "signal_level": "haemoglobin_vendor_processed",
            "absolute_unit_verified": False,
        },
        "solver": {"requested": "ar1_irls", "fallback_policy": "forbid", "confirmatory": True},
        "processed_hb": {"scientific_parameters_frozen": False},
        "flow_atoms": [
            {
                "id": operation,
                "atom_type": operation,
                "operation": operation,
                "category": "analysis",
                "position": {"x": 0, "y": 0},
            }
            for operation in (
                "frozen_manifest_discovery",
                "read_vendor_processed_hb",
                "ingest_frozen_events",
                "regularize_processed_hb_time",
                "compile_processed_hb_designs",
                "fit_processed_hb_first_level",
                "estimate_full_contrasts",
                "write_processed_hb_derivatives",
            )
        ],
    }
    errors = validate_flow_dict(flow)
    assert any("scientific_parameters_frozen=true" in error for error in errors)
    assert any("requires a non-empty covariance contract" in error for error in errors)


@pytest.mark.parametrize("invalid", [None, 17, {}, "invalid"])
def test_malformed_processed_containers_return_validation_errors(invalid):
    flow = _example()
    flow["metadata"] = {"order_policy": {"allow_empty_edges": True}}
    flow["flow_atoms"] = invalid
    assert any("must be an array" in err for err in validate_flow(flow).errors)
    flow = _example()
    flow["processed_hb"]["design"]["models"] = invalid
    assert any("models must be an array" in err for err in validate_flow(flow).errors)


@pytest.mark.parametrize("operation", ["optical_density", "bandpass_filter", "mbll_conversion", "tddr"])
@pytest.mark.parametrize("location", ["operation", "config", "atom_type"])
def test_processed_hb_rejects_raw_aliases_in_compiler_order(operation, location):
    flow = _example()
    atom = dict(id="extra", atom_type="preprocessing", category="preprocessing",
                position={"x": 0, "y": 0}, readiness_status="ready")
    atom[location] = {"operation": operation} if location == "config" else operation
    flow["flow_atoms"].append(atom)
    assert any("cannot use raw-intensity" in err for err in validate_flow(flow).errors)
