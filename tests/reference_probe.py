"""Execute the actual authored Atom with the independently checked case data."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.artifact_writer import _scientific_json_value
from fnirs_flow.execution.engine import RunContext
from fnirs_flow.execution.models import RunExecutionResult
from fnirs_flow.execution.operations import canonical_operation
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.flow.models import FlowEdge, FlowGraph
from fnirs_flow.infrastructure.canonical_json import canonical_json_sha256
from tests.test_atom_agi_native import _raw as _native_raw


class CompiledProbe:
    """Supply synthetic observations to the same Flow compiler and execution service as a project."""

    def __init__(self, template_id, catalogue, tmp_path, monkeypatch):
        self.template_id = template_id
        self.library, self.registry = catalogue
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.count = 0

    def execute(self, operation, context):
        self.count += 1
        base = self.tmp_path / str(self.count)
        native = self.registry.get(operation).execution_route == "native_adapter"
        configuration = _scientific_json_value(context.parameters)
        configuration.update(readiness_status="ready")
        if not native and context.raw is not None:
            configuration["observations"] = _scientific_json_value(context.raw)
        atom = self.library.create_atom(self.template_id, atom_id="tested", config_override=configuration)
        assert atom is not None and atom.operation == operation
        atoms, edges = [atom], []
        linked = context.parameters.get("_inputs", {}).get("events")
        if operation == "first_level_glm" or linked is not None:
            # Supply fixture outputs at real predecessor nodes. The tested node must
            # receive the observations through its compiled input edges.
            sources = [("beer_lambert_law", "haemoglobin")]
            sources.append(
                ("design_matrix", "design_matrix") if operation == "first_level_glm" else ("event_extraction", "events")
            )
            for template, handle in sources:
                source = self.library.create_atom(
                    template,
                    atom_id=handle,
                    config_override={"readiness_status": "ready"},
                )
                atoms.insert(0, source)
                edges.append(
                    FlowEdge(
                        id=handle,
                        source=source.id,
                        source_handle=handle,
                        target=atom.id,
                        target_handle="input_data" if operation == "first_level_glm" else handle,
                    )
                )
            atom.config.pop("_inputs", None)
            atom.config.pop("design_matrix", None)
        graph = FlowGraph(flow_id="scientific-template", flow_atoms=atoms, edges=edges)
        compiled = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True), base)
        node = compiled.execution_dag.atom_map()[atom.id]
        assert node.template_id == self.template_id and len(node.template_definition_sha256) == 64
        assert canonical_operation(node.operation) == canonical_operation(operation)
        if "observations" in configuration:
            assert node.parameters["observations"] == configuration["observations"]
        for key, configured in context.parameters.items():
            if not edges or key not in {"_inputs", "design_matrix"}:
                assert node.parameters[key] == configuration[key]
        output_dir = base / "outputs"
        values = []
        service = ExecutionService(
            registry=self.registry,
            atom_observer=lambda op, raw, params, val: (
                values.append(val) if canonical_operation(op) == canonical_operation(operation) else None
            ),
        )
        if edges:
            service._dispatch_preprocessing = lambda *args: context.raw.copy()
            original_execute = service.dispatcher.execute

            def dispatch(op, inputs):
                if op == "event_extraction":
                    return {"events": linked}
                if canonical_operation(op) == "build_design_matrix":
                    return context.parameters["design_matrix"]
                return original_execute(op, inputs)

            service.dispatcher.execute = dispatch
        dag = compiled.execution_dag.model_dump()
        if node.execution_scope == "group":
            atom_results = service.group_executor.execute_atoms(dag, output_dir)
        else:
            # Fixture replaces only the input reader. The compiled Atom uses the real dispatch and backend.
            filepath = "example.snirf"
            if canonical_operation(operation) == "read_run":
                from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

                filepath = configuration["filepath"]
                read_run = MneNirsAdapter.read_run

                def recording_with_receipt(adapter, path):
                    reading = read_run(adapter, path)
                    values.append(reading)
                    return reading

                self.monkeypatch.setattr(MneNirsAdapter, "read_run", recording_with_receipt)
            elif operation in {"bids_import", "nirx_reader", "hitachi_reader", "iss_reader", "techen_reader"}:
                # Vendor readers must own decoding. A generic SNIRF preload would fail here.
                filepath = configuration["filepath"]
            else:
                from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

                raw = context.raw if native and context.raw is not None else _native_raw(count=32)
                self.monkeypatch.setattr(MneNirsAdapter, "read_run", lambda *_: raw.copy())
            result = RunExecutionResult(run_id="fixture", status="running")
            service._execute_dag(RunContext(run_id="fixture", data_path=filepath), dag, output_dir, result)
            atom_results = result.atom_results
        receipt = next(item for item in atom_results if item.atom_id == atom.id)
        assert receipt.status == "completed", [(r.atom_id, r.status, r.error) for r in atom_results]
        assert len(values) == 1
        files = [art for art in receipt.artifacts if art["relative_path"]]
        assert files, receipt.artifacts
        for artifact in files:
            content = (output_dir / artifact["relative_path"]).read_bytes()
            assert hashlib.sha256(content).hexdigest() == artifact["checksum"]
            assert artifact["atom_id"] == node.atom_id
        if native:
            return values[0]
        (signed,) = [art for art in files if art["type"] == "ScientificResult"]
        content = (output_dir / signed["relative_path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == signed["checksum"]
        payload = json.loads(content)
        assert payload["template_id"] == node.template_id
        assert payload["template_definition_sha256"] == node.template_definition_sha256
        assert payload["compiled_parameters_sha256"] == canonical_json_sha256(node.parameters)
        assert payload["parameter_sources"] == node.parameter_sources
        assert payload["backend_id"] == "mne_nirs"
        assert payload["result"] == _scientific_json_value(values[0])
        if isinstance(values[0], Path):
            (document,) = [item for item in files if item["type"] == "ScientificReport"]
            assert document["checksum"] == payload["result"]["sha256"]
        return values[0]
