"""Dispatcher, compiled DAG and execution identity regressions."""

import json
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from fnirs_flow.execution import dag_payload, dag_scheduler, engine, plan_loader, task_inputs
from fnirs_flow.execution import operations as ops
from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler as Builtin
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.operation_contracts import OperationContext as Context
from fnirs_flow.execution.operation_contracts import OperationSpec as Spec
from fnirs_flow.execution.orchestrator_impl import ExecutionService
from fnirs_flow.execution.python_atoms import invoke_python_atom
from fnirs_flow.settings import Settings
from tests.test_acquisition_audit_fixes import convert, optical_model, signal  # noqa: F401


def test_alias_conflict_preserves_original_registry():
    registry = ops.OperationRegistry()
    spec = Spec("read", input_schemas=["signal", "mask"], supported_backends=["core"])
    registry.register(spec)
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register(Spec("other", aliases=["stale", "read"]))
    assert registry.list_operations() == ["read"]
    assert registry.validate_inputs("missing", set()) == ["Unknown operation: missing"]
    assert registry.validate_inputs("read", {"signal"}) == ["mask"]
    schemas = dict(input_schemas=[], output_schemas=["signal"])
    with pytest.raises(ValueError, match="Unknown"):
        registry.register_contract_variant("missing", "v", **schemas)
    registry.register_contract_variant("read", "v", **schemas)
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register_contract_variant("read", "v", **schemas)
    assert registry.validate_execution("read", backend_id="unknown", contract_variant_id="bad") == [
        "Operation read does not support backend unknown",
        "Operation read has no contract variant bad",
    ]


def test_handler_boundaries():
    registry = ops.OperationRegistry()
    spec = Spec("read")
    registry.register(spec)
    registry.register(Spec("locked", blocked_reason="not approved"))
    ctx = Context(NS(), None, {"units": "mm", "_private": 12})
    for key, reason in [("missing", "Unknown"), ("read", "no registered"), ("locked", "not approved")]:
        with pytest.raises(ValueError, match=reason):
            registry.execute(key, ctx)
    method = ops.BackendMethodOperationHandler(spec, "compute_channel_distances")
    with pytest.raises(ValueError, match="does not implement"):
        method.execute(ctx)
    ctx.adapter.compute_channel_distances = lambda **kw: kw
    assert method.execute(ctx) == {"units": "mm"}
    with pytest.raises(ValueError, match="unavailable"):
        ops.local_callable_factory("math", "missing")(spec).execute(ctx)


def test_empty_template_cannot_silently_disappear(monkeypatch):
    from fnirs_flow.registry import atom_templates

    monkeypatch.setattr(atom_templates, "refresh_method_atom_templates", lambda: None)
    monkeypatch.setattr(atom_templates, "ALL_METHOD_ATOM_TEMPLATES", [NS(operation="", atom_type="")])
    with pytest.raises(ValueError, match="operation"):
        ops.create_default_registry()


@pytest.mark.parametrize(
    "operation,error",
    [
        ("other", "no built-in"),
        ("read_run", "filepath"),
        ("hb_stimulus_inference", "haemoglobin"),
        ("cardiac_coupling_report", "optical-density"),
        ("short_channel_pca_design", "base design"),
        ("roi_output", "channel_results"),
    ],
)
def test_missing_inputs(operation, error):
    with pytest.raises(ValueError, match=error):
        params = {
            "cardiac_coupling_report": dict(band_low_hz=0.5, band_high_hz=1.5, window_seconds=5, step_seconds=1),
            "short_channel_pca_design": dict(short_channel_threshold=0.01, n_components=1),
        }
        Builtin(Spec(operation)).execute(Context(NS(), None, params.get(operation, {})))


def test_processing_errors_are_not_missing_optical_density(signal):  # noqa: F811
    with pytest.raises(ValueError, match="UNSUPPORTED"):
        Builtin(Spec("optical_density")).execute(Context(NS(versions={"cedalion": "1"}), signal, {}))

    def failed(*a, **kw):
        raise RuntimeError("incorrect sampling rate")

    with pytest.raises(RuntimeError, match="sampling"):
        Builtin(Spec("compute_qc")).execute(Context(NS(compute_qc=failed), signal, {}))


@pytest.mark.parametrize(
    "change,error",
    [
        ("short", "DPF_MODEL_DISTANCE"),
        ("wavelength", "WAVELENGTH_MISMATCH"),
        ("negative", "FACTOR_VALUES"),
        ("boolean", "FACTOR_VALUES"),
    ],
)
def test_impossible_path_factors(optical_model, change, error):  # noqa: F811
    raw, g, params = optical_model
    if change == "short":
        g["channels"][0]["distance_mm"] = 25
        params["model"] = "scholkmann_wolf_frontal"
    elif change == "wavelength":
        params["wavelengths_nm"] = [780, 780, 830]
    else:
        params["values"] = [6, True if change == "boolean" else -1, 6]
    with pytest.raises(ValueError, match=error):
        convert(raw, g, params)


def test_qc_and_nonfinite_exclusions_reach_fit():
    raw = NS(ch_names=["P1 hbo", "P1 hbr", "P2 hbo", "P2 hbr"])
    mask = {"channel_names": ["P2 760", "P1 760", "P1 850", "P2 850"], "bad_channel_mask": [False, False, False, True]}
    design = {"conditions": ["A"]}
    adapter = NS(fit_first_level_glm=lambda raw, dm, **kw: (dm, kw))
    params = dict(design_matrix=design, nonfinite_policy="drop_channels", _inputs=dict(qc_exclusions=mask))
    dm, opts = Builtin(Spec("first_level_glm")).execute(Context(adapter, raw, params, ExecutionService()))
    assert opts["nonfinite_policy"] == "drop_channels"
    assert dm["qc_excluded_indices"] == [2, 3] and "qc_excluded_indices" not in design


def test_legacy_nodes_do_not_relabel_unmanaged_glms():
    old = [
        dict(step_id="glm", node_type="first_level_glm", parameters={"noise_model": "ar1"}, **kw)
        for kw in (dict(execution_trust_level="manual"), dict(backend_operation="different"))
    ]
    legacy = {"nodes": [None, *old]}
    normalized = dag_payload.normalize_execution_dag_payload(legacy)
    assert [x["parameters"] for x in normalized["atoms"][1:]] == [{"noise_model": "ar1"}] * 2
    with pytest.raises(ValueError, match="atom"):
        plan_loader.validate_dag(legacy)


def test_dag_identity_and_no_cross_branch_injection():
    atom = dict(atom_id="glm", operation="first_level_glm")
    with pytest.raises(ValueError, match="Duplicate atom"):
        dag_scheduler.schedule_run_atoms({}, [atom, atom], [atom])
    with pytest.raises(ValueError, match="Unknown atoms"):
        dag_scheduler.schedule_run_atoms({"execution_layers": [["other"]]}, [atom], [atom])
    params = {}
    dag_scheduler.resolve_edge_dependency(
        "glm", atom, params, {"side": 123}, {"read"}, {"read": {"operation": "read_run"}}
    )
    assert params == {}


def test_python_atom_requires_result_and_cleans_up():
    before = set(sys.modules)
    for src, reason in [("compute = 1", "callable"), ("def compute(context): pass", "return an output")]:
        with pytest.raises(ValueError, match=reason):
            invoke_python_atom(src, "compute", Context(None, None, {}))
    assert not any(s.startswith("_fnirs_atom_") for s in set(sys.modules) - before)


def test_plan_resolution(tmp_path):
    p = tmp_path / "compiled"
    p.mkdir()
    req = ExecutionRequest(project_dir=str(tmp_path))
    for load in (plan_loader.load_plan, plan_loader.load_dag):
        with pytest.raises(FileNotFoundError):
            load(p)
    with pytest.raises(FileNotFoundError):
        plan_loader.resolve_runs(p, req)
    (p / "data_manifest.json").write_text(
        json.dumps({"subject_session_runs": [dict(subject="1", uri="external-data://source/a.snirf")]})
    )
    assert plan_loader.resolve_runs(p, req)[0].data_path == ""
    req.participant_labels = ["2"]
    with pytest.raises(ValueError, match="No data runs"):
        plan_loader.resolve_runs(p, req)
    (p / "data_manifest.json").unlink()
    (tmp_path / "text.csv").touch()
    node = dict(
        atom_id="a", operation="text_term_annotation", parameters={"text_path": "text.csv", "min_df": 1, "max_df": 1.0}
    )
    (p / "execution_dag.json").write_text(json.dumps({"atoms": [node]}))
    with pytest.raises(ValueError, match="standalone"):
        plan_loader.resolve_runs(p, req)


def test_disallow_shared_worker_environment(tmp_path, monkeypatch):
    from fnirs_flow.adapters.backend_worker_profiles import BackendWorkerProfile

    alias = tmp_path / "python"
    alias.symlink_to(sys.executable)
    monkeypatch.setattr(BackendWorkerProfile, "inspect", lambda *_: dict(prefix=sys.prefix))
    atoms = [dict(atom_id=name, backend_id=name, operation="read_run") for name in ("mne_nirs", "cedalion")]
    with pytest.raises(ValueError, match="VERSION_CONFLICT"):
        plan_loader.validate_dag(dict(atoms=atoms), Settings(backend_python_cedalion=alias))


def test_run_identity_and_dry_run_paths(tmp_path):
    with pytest.raises(ValueError, match="Unsafe"):
        engine._build_run_id(dict(subject="../bad"))
    p = tmp_path / "compiled"
    p.mkdir()
    (p / "execution_dag.json").write_text('{"atoms":[{"atom_id":"read","operation":"read_run"}]}')
    manifest = p / "data_manifest.json"
    row = dict(subject="01", path=str(tmp_path / "x.snirf"), events_path=str(tmp_path / "events.tsv"))
    manifest.write_text(json.dumps({"subject_session_runs": [row] * 3}))
    for kwargs in ({}, {"data_manifest_path": manifest}):
        plan = engine.dry_run(tmp_path, **kwargs)
        assert [r.run_id for r in plan.planned_runs] == ["sub-01", "sub-01_2", "sub-01_3"]
    engine._write_run_json(tmp_path, plan, "project://compiled")
    report = json.loads((tmp_path / "run_report.json").read_text())
    assert report["planned_runs"][0]["data_path"] == "x.snirf"
    assert report["planned_runs"][0]["events_path"] == "events.tsv"


def test_missing_distances_do_not_imply_zero_short_channels(tmp_path, monkeypatch):
    pytest.importorskip("mne_nirs")
    from fnirs_flow.adapters import mne_nirs_io as io
    from fnirs_flow.adapters import mne_nirs_preprocessing as pre

    raw = NS(info={"sfreq": 10.0})
    monkeypatch.setattr(io, "read_raw_snirf", lambda *a, **kw: raw)
    monkeypatch.setattr(io, "require_cw_intensity", lambda raw: None)
    monkeypatch.setattr(pre, "source_detector_distances", lambda info: np.array([np.nan]))
    events = tmp_path / "events.tsv"
    events.write_text("onset\tduration\ttrial_type\n1\t1\tA\n")
    assert task_inputs.inspect_mne_task_inputs(tmp_path / "raw", events, excluded_conditions=[], threshold=0.01) == (
        {"A": 1},
        None,
    )


def test_path_factors_must_not_convert_boolean_to_one():
    from fnirs_flow.acquisition.geometry import pathlength_factors

    with pytest.raises(ValueError, match="FACTOR_VALUES"):
        pathlength_factors([780, 830], values=[6, True], source="manual")
    with pytest.raises(ValueError, match="APPLICABILITY"):
        pathlength_factors(
            [780, 830], mode="scholkmann_wolf_frontal", age_years=True, region="frontal", source="manual"
        )
