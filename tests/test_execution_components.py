import json

import pytest

from fnirs_flow.compiler.execution_dag import ExecutionDag
from fnirs_flow.execution.acquisition_handlers import edge_inputs
from fnirs_flow.execution.dag_payload import assert_atom_security, normalize_execution_dag_payload
from fnirs_flow.execution.dag_scheduler import DAGScheduler, bind_named_result_inputs, resolve_edge_dependency
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.group_executor import GroupExecutor
from fnirs_flow.execution.operation_dispatcher import OperationDispatcher
from fnirs_flow.execution.operations import (
    CallableOperationHandler,
    OperationContext,
    OperationRegistry,
    OperationSpec,
    create_default_registry,
)
from fnirs_flow.execution.run_executor import RunExecutor


def test_named_analysis_inputs_use_the_linked_result_with_its_metadata():
    selected = {"design_matrix": [[1, 2]], "regressor_names": ["condition", "constant"]}
    state = {"selected-design": selected, "other-design": {"design_matrix": [[0, 0]]}}
    params = {}
    bind_named_result_inputs(
        "glm", "first_level_glm", params, state,
        [
            {"source": "selected-design", "target": "glm", "target_handle": "design_matrix"},
            {"source": "other-design", "target": "other-glm", "target_handle": "design_matrix"},
        ],
    )
    assert params["design_matrix"] is selected


def test_execution_dag_security_gate_blocks_quarantined_atom():
    with pytest.raises(ValueError, match="QUARANTINED_ATOMS.*local-1"):
        assert_atom_security(
            {"atoms": [{"atom_id": "local-1", "security_status": "quarantined"}]}
        )


def test_execution_dag_security_gate_allows_trusted_atom():
    assert_atom_security({"atoms": [{"atom_id": "local-1", "security_status": "trusted"}]})


def test_legacy_execution_dag_resolves_dual_written_atoms_and_the_mne_ols_label():
    atom = {
        "step_id": "glm",
        "atom_id": None,
        "node_type": "first_level_glm",
        "atom_type": None,
        "parameters": {"noise_model": "ar1"},
    }
    legacy = {"schema_version": "0.1.0", "nodes": [atom], "atoms": [atom]}
    normalized = normalize_execution_dag_payload(legacy)
    assert normalize_execution_dag_payload(normalized) == normalized
    glm = ExecutionDag.model_validate(normalized).atom_map()["glm"]
    assert glm.atom_type == "first_level_glm"
    assert glm.parameters["noise_model"] == "ols"
    assert glm.parameter_sources["noise_model"] == "legacy_mne_ar1_label"
    assert legacy["nodes"][0]["parameters"]["noise_model"] == "ar1"

    current = {"schema_version": "0.1.0", "atoms": [{
        "atom_id": "glm", "atom_type": "first_level_glm", "parameters": {"noise_model": "ar1"},
    }]}
    assert normalize_execution_dag_payload(current) == current


def test_legacy_pearson_uses_the_connected_hb_data_port():
    import numpy as np

    registry = create_default_registry()
    assert registry.canonicalize("connectivity_analysis") == "pearson"
    haemoglobin = np.array([[1, 2, 3, 4], [4, 3, 2, 1]])
    wrong_raw = np.array([[1, 2, 3, 4], [1, 2, 3, 4]])
    result = registry.execute(
        "connectivity_analysis",
        OperationContext(adapter=object(), raw=wrong_raw, parameters={"_inputs": {"hb_data": haemoglobin}}),
    )
    np.testing.assert_allclose(result, [[1, -1], [-1, 1]])


def test_legacy_pearson_persists_the_result_without_a_template_id(monkeypatch, tmp_path):
    pytest.importorskip("mne")
    import numpy as np

    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.orchestrator_impl import ExecutionService
    from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256

    monkeypatch.setattr(MneNirsAdapter, "read_run", lambda *_: np.array([[1, 2, 3, 4], [4, 3, 2, 1]]))
    dag = {"nodes": [{
        "step_id": "connectivity",
        "node_type": "connectivity_analysis",
        "category": "analysis",
        "parameters": {"metric": "correlation", "fisher_z": True},
    }]}
    run = RunExecutionResult(run_id="legacy", status="running")
    ExecutionService()._execute_dag(RunContext(run_id=run.run_id, data_path="input.snirf"), dag, tmp_path, run)

    receipt, = run.atom_results
    assert receipt.status == "completed", receipt.error
    artifact, = receipt.artifacts
    assert artifact["type"] == "ScientificResult"
    payload = json.loads((tmp_path / artifact["relative_path"]).read_text(encoding="utf-8"))
    assert payload["operation"] == "connectivity_analysis"
    assert payload["template_id"] is None
    assert payload["compiled_parameters_sha256"] == canonical_json_sha256({})
    np.testing.assert_allclose(payload["result"], [[1, -1], [-1, 1]])


def test_legacy_discovery_supplies_the_preloaded_run_only_on_the_raw_edge():
    discovery = {"status": "skipped", "data": None}
    raw = object()
    edges = [
        {"source": "discover", "source_handle": "data_manifest", "target": "od", "target_handle": "raw_data"},
        {"source": "discover", "source_handle": "data_manifest", "target": "od", "target_handle": "data_manifest"},
    ]
    inputs = edge_inputs("od", edges, {"discover": discovery}, legacy_discovery_raw={"discover": raw})
    assert inputs == {"raw_data": raw, "data_manifest": discovery}
    with pytest.raises(ValueError, match="INPUT_AMBIGUOUS"):
        edge_inputs("od", [*edges, edges[0]], {"discover": discovery}, legacy_discovery_raw={"discover": raw})


def test_run_executor_projects_atom_failure_into_run_summary(tmp_path):
    from fnirs_flow.execution.models import AtomExecutionResult

    class FakeService:
        def _check_cancelled(self):
            return None

        def _execute_dag(self, _run_ctx, _dag, _outdir, result, continue_on_failure=True):
            assert continue_on_failure
            result.status = "failed"
            result.atom_results.append(
                AtomExecutionResult(
                    atom_id="glm",
                    status="failed",
                    error_code="GLM_INPUT_NONFINITE",
                    error="GLM input contains non-finite values",
                )
            )

        def _write_run_outputs(self, _result, _outdir):
            raise AssertionError("failed runs must not write result tables")

    data_path = tmp_path / "run.snirf"
    data_path.write_bytes(b"fixture")
    dag = {
        "atoms": [{"atom_id": "glm", "execution_scope": "run"}],
        "execution_layers": [["glm"]],
    }
    result = RunExecutor(FakeService()).execute(
        RunContext(run_id="sub-01", data_path=str(data_path)), {}, dag, tmp_path
    )

    assert result.planned_steps == ["glm"]
    assert result.failed_step == "glm"
    assert result.failed_error_code == "GLM_INPUT_NONFINITE"
    assert result.failed_error == "GLM input contains non-finite values"


def test_run_executor_finalizes_early_failed_host_return(tmp_path):
    from fnirs_flow.execution.models import AtomExecutionResult

    class FakeService:
        def _check_cancelled(self):
            return None

        def _execute_dag(self, _run_ctx, _dag, _outdir, result, continue_on_failure=True):
            assert not continue_on_failure
            result.atom_results.append(
                AtomExecutionResult(
                    atom_id="glm",
                    status="failed",
                    error_code="EXECUTION_VALIDATION_ERROR",
                    error="invalid join",
                )
            )
            # Simulate a host that returns immediately without finalizing the run.

        def _write_run_outputs(self, _result, _outdir):
            raise AssertionError("failed runs must not write result tables")

    data_path = tmp_path / "run.snirf"
    data_path.write_bytes(b"fixture")
    result = RunExecutor(FakeService()).execute(
        RunContext(run_id="sub-01", data_path=str(data_path)),
        {},
        {"atoms": [{"atom_id": "glm", "execution_scope": "run"}]},
        tmp_path,
        continue_on_failure=False,
    )

    assert result.status == "failed"
    assert result.failed_step == "glm"
    assert result.failed_error == "invalid join"


def test_dag_scheduler_splits_intra_layer_dependencies():
    layers = DAGScheduler.normalize_layers([["b", "a"]], [{"source": "a", "target": "b"}])
    assert layers == [["a"], ["b"]]


def test_dag_scheduler_rejects_cycle():
    with pytest.raises(ValueError, match="Cycle"):
        DAGScheduler.normalize_layers(
            [["a", "b"]],
            [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
        )


def test_dag_scheduler_repairs_cross_layer_dependency_and_rejects_cross_layer_cycle():
    assert DAGScheduler.normalize_layers(
        [["dependent"], ["source"]],
        [{"source": "source", "target": "dependent"}],
    ) == [["source"], ["dependent"]]

    with pytest.raises(ValueError, match="Cycle"):
        DAGScheduler.normalize_layers(
            [["a"], ["b"]],
            [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
        )


def test_dag_scheduler_rejects_duplicate_layer_membership():
    with pytest.raises(ValueError, match="Duplicate atom"):
        DAGScheduler.normalize_layers([["a"], ["a"]], [])


def test_group_executor_honors_edge_order_for_group_atoms(tmp_path):
    table_path = tmp_path / "participants.tsv"
    table_path.write_text("participant_id\tinclude\tgroup\nsub-01\t1\tcontrol\n", encoding="utf-8")
    dag = {
        "atoms": [
            {
                "atom_id": "labels",
                "operation": "participant_label_projection",
                "execution_scope": "group",
                "parameters": {"label_column": "group"},
            },
            {
                "atom_id": "participants",
                "operation": "participant_table_input",
                "execution_scope": "group",
                "parameters": {"path": str(table_path)},
            },
        ],
        "execution_layers": [["labels"], ["participants"]],
        "edges": [{"source": "participants", "target": "labels"}],
    }

    results = GroupExecutor(object()).execute_atoms(dag, tmp_path)

    assert [(result.atom_id, result.status) for result in results] == [
        ("participants", "completed"),
        ("labels", "completed"),
    ]


def test_edge_dependency_resolver_uses_actual_predecessor_and_rejects_ambiguity():
    atom = {"operation": "first_level_glm"}
    params = {}
    atom_map = {
        "design": {"operation": "build_design_matrix"},
        "unrelated": {"operation": "compute_qc"},
    }
    resolve_edge_dependency("glm", atom, params, {"design": "matrix"}, {"design", "unrelated"}, atom_map)
    assert params["design_matrix"] == "matrix"

    with pytest.raises(ValueError, match="ambiguous"):
        resolve_edge_dependency(
            "glm",
            atom,
            {},
            {"a": 1, "b": 2},
            {"a", "b"},
            {"a": {"operation": "build_design_matrix"}, "b": {"operation": "build_design_matrix"}},
        )


def test_execution_dag_accepts_legacy_nodes_but_serializes_atoms_only():
    dag = ExecutionDag.model_validate(normalize_execution_dag_payload(
        {
            "flow_id": "legacy",
            "nodes": [{"step_id": "a", "node_type": "read_run"}],
        }
    ))
    dumped = dag.model_dump()
    assert [atom.atom_id for atom in dag.atoms] == ["a"]
    assert "nodes" not in dumped


def test_operation_aliases_are_registry_metadata():
    registry = OperationRegistry()
    registry.register(OperationSpec(operation_id="canonical", aliases=["alias"]))
    dispatcher = OperationDispatcher(registry)
    assert dispatcher.require_registered("alias") == "canonical"


def test_unregistered_operation_fails_before_dispatch():
    with pytest.raises(ValueError, match="Unknown operation"):
        OperationDispatcher(OperationRegistry()).require_registered("missing")


def test_new_operation_executes_without_dispatcher_change():
    registry = OperationRegistry()
    spec = OperationSpec(
        operation_id="custom",
        handler_factory=lambda registered: CallableOperationHandler(
            registered,
            lambda context: context.parameters["value"] * 2,
        ),
    )
    registry.register(spec)
    assert registry.execute("custom", OperationContext(None, None, {"value": 3})) == 6


def test_operation_contract_requires_declared_capabilities_and_handler():
    registry = OperationRegistry()
    registry.register(OperationSpec(operation_id="needs-cap", capabilities=["cap-a"]))
    errors = registry.validate_execution(
        "needs-cap",
        required_capabilities=set(),
        require_handler=True,
    )
    assert errors == [
        "Operation needs-cap is missing required capability declarations: cap-a",
        "Operation needs-cap has no registered handler",
    ]


def test_scientific_and_core_handlers_are_explicitly_registered():
    registry = create_default_registry()
    optical_density = registry.get("optical_density")
    group_design = registry.get("group_design_matrix")
    assert optical_density is not None
    assert set(optical_density.backend_handler_factories) == {"mne_nirs", "cedalion"}
    assert group_design is not None
    assert set(group_design.backend_handler_factories) == {"core"}


def test_run_and_group_executors_are_independent_boundaries(tmp_path):
    class FakeService:
        def _check_cancelled(self):
            return None

        def _execute_dag(self, _run_ctx, _dag, _outdir, result, continue_on_failure=True):
            assert continue_on_failure
            result.status = "completed"

        def _write_run_outputs(self, result, outdir):
            (outdir / f"{result.run_id}.txt").write_text("done", encoding="utf-8")

        def _execute_group_scope_atoms(self, dag, outdir):
            return [(dag["id"], outdir.name)]

        def _generate_group_summary(self, runs, outdir, *, group_config=None):
            return outdir / str((group_config or {}).get("name", "summary"))

    service = FakeService()
    data_path = tmp_path / "run.snirf"
    data_path.write_bytes(b"fixture")
    context = RunContext(run_id="sub-01", data_path=str(data_path))
    run_result = RunExecutor(service).execute(context, {}, {}, tmp_path)
    assert run_result.status == "completed"
    assert (tmp_path / "sub-01.txt").read_text(encoding="utf-8") == "done"
    group = GroupExecutor(service)
    assert group.execute_atoms({"id": "g"}, tmp_path) == [("g", tmp_path.name)]
    assert group.generate_summary([], tmp_path, group_config={"name": "result"}) == tmp_path / "result"
