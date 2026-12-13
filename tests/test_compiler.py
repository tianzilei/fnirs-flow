"""Tests for flow compiler."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.compiler.matching import canonical_flow_snapshot, flows_match

pytestmark = pytest.mark.core


class TestFlowMatching:
    @staticmethod
    def _demo_flow() -> dict:
        path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        return json.loads(path.read_text())

    def test_normalized_snapshot_matches_equivalent_flow(self):
        demo_flow_dict = self._demo_flow()
        snapshot = canonical_flow_snapshot(demo_flow_dict)
        assert flows_match(demo_flow_dict, snapshot)

    def test_structural_change_does_not_match(self):
        demo_flow_dict = self._demo_flow()
        changed = {**demo_flow_dict, "name": "Changed name"}
        assert not flows_match(demo_flow_dict, changed)


class TestCompiler:
    def test_study_design_contract_is_copied_into_executable_atoms(self, tmp_path):
        path = Path(__file__).parent.parent / "configs" / "demo_task_glm_real.json"
        result = compile_flow(json.loads(path.read_text(encoding="utf-8")), tmp_path / "output")
        atoms = {atom.atom_id: atom for atom in result.execution_dag.atoms}

        assert atoms["design_matrix"].parameters["conditions"] == [
            "Tapping/Left",
            "Tapping/Right",
            "Control",
        ]
        assert atoms["design_matrix"].parameters["excluded_event_conditions"] == ["15.0"]
        assert atoms["estimate_contrast"].parameters["contrasts"][0]["conditions"] == [
            "Tapping/Left",
            "Tapping/Right",
            "Control",
        ]

    def test_compile_demo_flow(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())
        result = compile_flow(flow_dict, tmp_path / "output")

        assert result.plan is not None
        assert result.execution_dag is not None
        assert "flow_hash" not in result.plan

    def test_compile_flow_atoms_only_input(self, tmp_path):
        flow_dict = {
            "schema_version": "0.2.0",
            "flow_id": "atoms-only",
            "flow_atoms": [
                {
                    "id": "a1",
                    "atom_type": "optical_density",
                    "template_id": "optical_density",
                    "operation": "optical_density",
                    "category": "preprocessing",
                    "position": {"x": 0, "y": 0},
                    "config": {"operation": "optical_density"},
                    "ports": [
                        {
                            "name": "od_data",
                            "direction": "out",
                            "schema": "OpticalDensityData",
                            "required": True,
                        },
                    ],
                    "evidence_refs": ["ev-1"],
                    "status": "configured",
                    "execution_trust_level": "builtin_managed",
                },
            ],
            "edges": [],
        }

        result = compile_flow(flow_dict, tmp_path / "output")

        assert len(result.flow_graph.nodes) == 1
        dag_node = result.execution_dag.nodes[0]
        assert dag_node.atom_id == "a1"
        assert dag_node.atom_type == "optical_density"
        assert dag_node.template_id == "optical_density"
        assert dag_node.evidence_refs == ["ev-1"]

    def test_generates_plan_json(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())
        result = compile_flow(flow_dict, tmp_path / "output")

        # result.outdir points to compiled/ subdirectory
        plan_path = result.outdir / "plan.json"
        assert plan_path.exists()
        plan = json.loads(plan_path.read_text())
        assert plan["schema_version"] == "0.2.0"
        assert plan["flow_id"] == "demo-task-001"
        assert "preprocessing_chain" not in plan
        assert "analysis_chain" not in plan
        # MethodAtom-first chains are canonical.
        assert "preprocessing_atoms" in plan
        assert "analysis_atoms" in plan
        assert len(plan["method_atoms"]) == len(result.execution_dag.atoms)
        assert len(plan["preprocessing_atoms"]) > 0
        first_atom = plan["preprocessing_atoms"][0]
        assert "atom_id" in first_atom
        assert "atom_type" in first_atom

    def test_generates_execution_dag(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())
        result = compile_flow(flow_dict, tmp_path / "output")

        dag_path = result.outdir / "execution_dag.json"
        assert dag_path.exists()
        dag = json.loads(dag_path.read_text())
        assert len(dag["atoms"]) > 0
        assert "nodes" not in dag
        assert len(dag["execution_layers"]) > 0

    def test_generates_manifests(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())
        result = compile_flow(flow_dict, tmp_path / "output")

        # result.outdir points to compiled/ subdirectory
        assert (result.outdir / "adapter_manifest.json").exists()
        assert (result.outdir / "risk_register.json").exists()
        assert (result.outdir / "reporting_checklist.json").exists()
        assert (result.outdir / "artifact_manifest.json").exists()
        assert (result.outdir / "reproducibility_manifest.json").exists()
        assert (result.outdir / "method_atom_manifest.json").exists()

    def test_compilation_embeds_used_local_atom_declaration(self, tmp_path, minimal_flow_factory):
        flow = minimal_flow_factory()
        local_atom = flow["nodes"][1]
        local_atom.update(
            {
                "template_id": "local_optical_density",
                "origin": "imported",
                "execution_trust_level": "imported_custom",
                "security_status": "quarantined",
                "capability_manifest": {
                    "allowed_operations": ["optical_density"],
                    "network": False,
                    "shell": False,
                },
                "template_snapshot": {
                    "template_id": "local_optical_density",
                    "name": "Local optical density",
                    "category": "preprocessing",
                    "atom_type": "optical_density",
                    "operation": "optical_density",
                    "implementation_module": "workshop_atoms.optical_density",
                    "implementation_callable": "execute",
                    "metadata": {
                        "local_atom_file": "C:/Users/example/.fnirsflow/atoms/local.py",
                    },
                },
            }
        )

        result = compile_flow(flow, tmp_path / "local-output")
        manifest = json.loads((result.outdir / "method_atom_manifest.json").read_text())
        record = next(item for item in manifest["atoms"] if item["atom_id"] == "node-2")
        definition_path = result.outdir / record["embedded_definition"]
        definition = json.loads(definition_path.read_text(encoding="utf-8"))
        plan = json.loads((result.outdir / "plan.json").read_text(encoding="utf-8"))
        dag = json.loads((result.outdir / "execution_dag.json").read_text(encoding="utf-8"))

        assert manifest["embedded_local_atom_count"] == 1
        assert definition["implementation_module"] == "workshop_atoms.optical_density"
        assert definition["metadata"]["local_atom_file"] == "local.py"
        assert plan["preprocessing_atoms"][0]["execution_trust_level"] == "imported_custom"
        assert dag["atoms"][1]["security_status"] == "quarantined"

    def test_deterministic_output(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())

        r1 = compile_flow(flow_dict, tmp_path / "out1")
        r2 = compile_flow(flow_dict, tmp_path / "out2")

        plan1 = json.loads((r1.outdir / "plan.json").read_text())
        plan2 = json.loads((r2.outdir / "plan.json").read_text())
        assert plan1 == plan2

    def test_topological_ordering(self, tmp_path):
        demo_path = Path(__file__).parent.parent / "configs" / "demo_task_flow.json"
        flow_dict = json.loads(demo_path.read_text())
        result = compile_flow(flow_dict, tmp_path / "output")

        dag = result.execution_dag
        # Verify that for each node, all dependencies appear in earlier layers
        node_layer_map: dict[str, int] = {}
        for i, layer in enumerate(dag.execution_layers):
            for nid in layer:
                node_layer_map[nid] = i

        for dag_node in dag.nodes:
            node_layer = node_layer_map.get(dag_node.step_id, -1)
            for dep in dag_node.dependencies:
                dep_layer = node_layer_map.get(dep, -1)
                assert dep_layer < node_layer, (
                    f"Node {dag_node.step_id} (layer {node_layer}) depends on {dep} (layer {dep_layer})"
                )

    def test_ai_draft_pending_confirmation_blocks_compile(self, tmp_path, minimal_flow_factory):
        flow = minimal_flow_factory(metadata={
            "ai_generation": {
                "requires_user_confirmation": ["contrast"],
                "confirmed_parameters": [],
                "not_used_for_execution": True,
            }
        })

        with pytest.raises(ValueError, match="fatal risks"):
            compile_flow(flow, tmp_path / "blocked")

    def test_ai_confirmation_and_metadata_are_preserved(self, tmp_path, minimal_flow_factory):
        flow = minimal_flow_factory(metadata={
            "ai_generation": {
                "model": "test-model",
                "requires_user_confirmation": ["contrast"],
                "confirmed_parameters": ["contrast"],
                "confirmed_by": "human-reviewer",
                "confirmed_at": "2026-07-13T12:00:00+08:00",
                "not_used_for_execution": True,
            }
        })

        result = compile_flow(flow, tmp_path / "confirmed")
        plan = json.loads((result.outdir / "plan.json").read_text())
        record = json.loads((result.outdir / "parameter_confirmation_record.json").read_text())

        assert plan["metadata"]["ai_generation"]["model"] == "test-model"
        assert record["pending"] == []
        assert record["confirmed_by"] == "human-reviewer"

    def test_group_scope_is_compiled_for_participant_metadata_atoms(self, tmp_path):
        flow = {
            "schema_version": "0.3.0",
            "flow_id": "group-scope",
            "nodes": [
                {
                    "id": "participants",
                    "type": "participant_table_input",
                    "atom_type": "participant_table_input",
                    "operation": "participant_table_input",
                    "category": "data",
                    "config": {},
                    "position": {"x": 0, "y": 0},
                    "readiness_status": "ready",
                    "ports": [
                        {"name": "participant_table", "direction": "out", "schema": "ParticipantTable"},
                    ],
                },
                {
                    "id": "design",
                    "type": "group_design_matrix",
                    "atom_type": "group_design_matrix",
                    "operation": "group_design_matrix",
                    "category": "design",
                    "config": {},
                    "position": {"x": 100, "y": 0},
                    "readiness_status": "ready",
                    "ports": [
                        {"name": "participant_table", "direction": "in", "schema": "ParticipantTable"},
                        {"name": "group_design_matrix", "direction": "out", "schema": "GroupDesignMatrix"},
                    ],
                },
            ],
            "edges": [
                {
                    "id": "e1",
                    "source": "participants",
                    "target": "design",
                    "source_handle": "participant_table",
                    "target_handle": "participant_table",
                }
            ],
        }

        result = compile_flow(flow, tmp_path / "output")

        dag = {node.atom_id: node for node in result.execution_dag.nodes}
        assert dag["participants"].execution_scope == "group"
        assert dag["design"].execution_scope == "group"
        assert result.plan["execution"]["scopes"]["group"] == ["participants", "design"]


def test_capability_hashes_across_interpreters(tmp_path):
    import os
    import subprocess
    import sys

    from fnirs_flow.flow.canonical_json import canonical_json_sha256

    script = """
import json, sys
from pathlib import Path
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.flow.schemas import flow_to_dict, load_flow_from_dict
data = json.loads(Path("configs/demo_task_glm_real.json").read_text())
caps = ["write", "analysis", "report", "read"]
data["nodes"][0]["required_capabilities"] = caps
data["nodes"][1]["backend_binding"] = {"backend_id": "mne_nirs", "required_capabilities": caps}
serialized = flow_to_dict(load_flow_from_dict(data))
json.dumps(serialized)
result = compile_flow(data, Path(sys.argv[1]))
print(result.flow_hash)
"""
    hashes = []
    for seed in ("1", "2", "3"):
        output = tmp_path / seed
        digest = subprocess.check_output(
            [sys.executable, "-c", script, str(output)], text=True,
            cwd=Path(__file__).parents[1], env=dict(os.environ, PYTHONHASHSEED=seed),
        ).strip()
        folder = output / "compiled"
        manifest = json.loads((folder / "reproducibility_manifest.json").read_text())
        hashes.append(manifest["canonical_json_sha256"])
        assert manifest["environment"]["pydantic"]
        assert manifest["flow_hash"] == hashes[-1]["flow.json"] == digest
        for name in ("flow.json", "plan.json", "execution_dag.json"):
            assert canonical_json_sha256(json.loads((folder / name).read_text())) == hashes[-1][name]
    assert hashes[0] == hashes[1] == hashes[2]


@pytest.mark.parametrize("directory", ["compiled", "."])
def test_dry_run_identifies_actual_dag(tmp_path, directory):
    from hashlib import sha256

    from fnirs_flow.execution.engine import dry_run

    plan = tmp_path / "alternate"
    dag = plan / directory / "execution_dag.json"
    dag.parent.mkdir(parents=True)
    dag.write_text('{"atoms": [], "execution_layers": []}')
    dry_run(plan, outdir=tmp_path)
    reports = tmp_path / "derivatives/reports"
    data = json.loads((reports / "run_report.json").read_text())
    md = (reports / "run_report.md").read_text()
    digest = sha256(dag.read_bytes()).hexdigest()
    assert data["summary"]["dag_relative_path"] == dag.relative_to(plan).as_posix()
    assert data["summary"]["dag_sha256"] == digest and digest in md
    assert str(tmp_path) not in md + json.dumps(data)
    assert data["plan_dir"] == ("project://outputs" if directory == "." else "project://outputs/compiled")
