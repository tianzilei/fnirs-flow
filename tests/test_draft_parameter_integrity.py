"""Model-suggested parameters remain subordinate to each Atom's scientific contract."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from fnirs_flow.ai import draft_generator as draft
from fnirs_flow.ai import openai_compatible as provider
from fnirs_flow.ai import parameter_contract as params


def test_drafts_fail_when_a_required_template_disappears(monkeypatch):
    with pytest.raises(ValueError, match="SNIRF"):
        draft.generate_draft_flow("task", data_format="nirs")
    assert draft._scenario_template_plan("other", ["task"]) == [("task", "task")]
    with pytest.raises(ValueError, match="condition"):
        draft.generate_draft_flow("task", conditions=["task"], model_conditions=["other"])
    lib = draft.MethodAtomLibrary
    with monkeypatch.context() as patch:
        patch.setattr(lib, "create_atom", lambda *a, **kw: None)
        with pytest.raises(ValueError, match="required"):
            draft.generate_draft_flow("task")
    get = lib.get
    calls = []

    def disappear(self, key):
        calls.append(key)
        return get(self, key) if calls.count(key) == 1 else None

    monkeypatch.setattr(lib, "get", disappear)
    with pytest.raises(ValueError, match="required"):
        draft.generate_draft_flow("task")


def spec(kind, **kw):
    return dict(type=kind, minimum=None, maximum=None, choices=[], **kw)


def test_template_limits_are_never_widened():
    values = dict(ppf=5, hidden=1, window=2)
    template = SimpleNamespace(
        default_config=values,
        parameter_options={},
        parameter_specs={
            "hidden": {"read_only": True},
            "ppf": {"type": "number", "range": [4, 6]},
            "window": {"type": "integer"},
        },
    )
    fields = params.parameter_context(template, values)
    assert "hidden" not in fields
    assert not params.matches_parameter(2.5, fields["window"])
    assert params.matches_parameter(5, fields["ppf"])
    assert not params.matches_parameter(8, fields["ppf"])


@pytest.mark.parametrize("rate", [None, 0, True, float("nan"), float("inf")])
def test_nyquist_requires_a_finite_physical_rate(rate):
    for key, value, kind in [("freqs", [1.0], "number-list"), ("h_freq", 0.2, "number")]:
        with pytest.raises(ValueError, match="sampling rate"):
            params.validate_parameter_patch("filtering", {}, {key: spec(kind)}, {key: value}, sampling_rate_hz=rate)


def test_notch_contract_accepts_only_positive_aligned_widths():
    fields = dict(freqs=spec("number-list"), notch_widths=spec("number"))
    for patch in [{"freqs": [2.0]}, {"freqs": [1.0, 3.0], "notch_widths": 0.5}]:
        assert (
            params.validate_parameter_patch("filtering", dict(filter_type="notch"), fields, patch, sampling_rate_hz=10)
            == []
        )
    fields["notch_widths"] = spec("number-list")
    with pytest.raises(ValueError):
        params.validate_parameter_patch(
            "filtering",
            dict(filter_type="notch"),
            fields,
            dict(freqs=[1.0, 3.0], notch_widths=[0.2, 0.3, 0.4]),
            sampling_rate_hz=10,
        )


def test_blocked_drafts_remain_blocked_and_reject_truncated_confirmation():
    flow = {
        "metadata": {"ai_generation": {}},
        "flow_atoms": [dict(id="a", operation="beer_lambert_law", config={"ppf": 4}, readiness_status="blocked")],
    }
    params.populate_parameter_reviews(flow)
    assert flow["flow_atoms"][0]["readiness_status"] == "blocked"
    assert any("ppf" in value for value in flow["metadata"]["ai_generation"]["parameter_review_items"])
    flow["metadata"]["ai_generation"]["requires_user_confirmation"] = ["x" * 1025]
    with pytest.raises(ValueError, match="limits"):
        params.populate_parameter_reviews(flow, refresh=True)


def test_model_updates_are_atomic_and_must_match_design():
    flow = dict(
        metadata={"ai_generation": dict(assumptions=[], requires_user_confirmation=[])},
        flow_atoms=[
            dict(id=key, operation=op, config=dict(hrf_model="glover", drift_order=1, drift_model="polynomial"))
            for key, op in [("n_design_matrix", "build_design_matrix"), ("n_first_level_glm", "first_level_glm")]
        ],
    )
    fields = {atom["id"]: {"drift_order": spec("integer")} for atom in flow["flow_atoms"]}
    original = deepcopy(flow)
    suggestion = dict(assumptions=[], review_items=[], overrides={"n_design_matrix": {"drift_order": 2}})
    for malformed in [
        dict(suggestion, assumptions=None),
        dict(suggestion, overrides={"n_design_matrix": []}),
        suggestion,
    ]:
        with pytest.raises(ValueError):
            provider._flow_overrides(flow, fields, malformed)
        assert flow == original
    suggestion["overrides"]["n_first_level_glm"] = {"drift_order": 2}
    provider._flow_overrides(flow, fields, suggestion)
    assert all(node["config"]["drift_order"] == 2 for node in flow["flow_atoms"])


def test_choices_do_not_bypass_clinical_threshold_limits():
    fields = dict(type="number", choices=[0.1, 0.8, 2], minimum=0, maximum=1)
    assert params.matches_parameter(0.8, fields)
    assert not params.matches_parameter(2, fields)
    values = {"sci_threshold": 0.85}
    template = SimpleNamespace(
        default_config=values,
        parameter_options={},
        parameter_specs={"sci_threshold": {"type": "number", "range": [0.8, 0.9]}},
    )
    assert params.parameter_context(template, values)["sci_threshold"]["minimum"] == 0.8


def test_boolean_fields_require_actual_booleans():
    spec = {"choices": [], "type": "boolean"}
    assert params.matches_parameter(False, spec)
    assert not params.matches_parameter(0, spec)
