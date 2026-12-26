"""CLI result propagation and offline dependency-plan lifecycle."""

import json
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fnirs_flow import cli_commands as cli
from fnirs_flow.dependencies.models import DependencyPlan


def test_missing_inputs_are_not_success(tmp_path):
    missing = tmp_path / "absent.json"
    args = Namespace(flow_json=missing, plan_dir=tmp_path, dataset_id="vendor-processed-hb")
    for cmd in (cli.cmd_validate, cli.cmd_compile, cli.cmd_discover, cli.cmd_export, cli.cmd_deps_resolve):
        assert cmd(args) == 1
    assert cli.cmd_deps_resolve(Namespace(flow_json=tmp_path)) == 1
    assert cli.cmd_split_processed_hb(Namespace(channels=None, start=1.0, end=None)) == 1
    assert cli.cmd_split_processed_hb(Namespace(channels="2, A, ", start=None, end=None, source=missing)) == 1


@pytest.mark.parametrize("is_valid,fatal,code", [(True, False, 0), (True, True, 1), (False, False, 1)])
def test_validation_includes_risk_severity(tmp_path, monkeypatch, capsys, is_valid, fatal, code):
    from fnirs_flow.application import flow_use_cases

    flow = tmp_path / "flow.json"
    flow.write_text('{"flow_id": "project"}')
    report = SimpleNamespace(
        is_valid=is_valid,
        has_fatal_risks=fatal,
        warnings=["limited data"],
        errors=[],
        risks=[SimpleNamespace(severity="fatal" if fatal else "warning", message="check grid")],
    )
    monkeypatch.setattr(flow_use_cases, "validate_flow_payload", lambda payload: report)
    assert cli.cmd_validate(Namespace(flow_json=flow)) == code
    text = capsys.readouterr().out
    assert ("Fatal risks" in text) == fatal
    assert ("limited data" in text) == (code == 0)


@pytest.mark.parametrize("skips", [0, 1])
def test_processed_hb_forwards_filters_and_reports_skips(tmp_path, monkeypatch, capsys, skips):
    from fnirs_flow.execution import processed_hb_pipeline

    compiled = tmp_path / "compiled"
    compiled.mkdir()
    manifest = compiled / "data_manifest.json"
    manifest.write_text('{"data_branch": "vendor_processed_hb"}')
    args = Namespace(plan_dir=tmp_path, outdir=tmp_path, task_label=["task"], record_pair_id=["pair"])
    for cmd in (cli.cmd_run, cli.cmd_dry_run):
        assert cmd(args) == 1
    args.task_label = None
    runner = Mock(
        return_value=dict(
            successful_record_pairs=1,
            exclusions=skips,
            derivatives="out",
            artifacts={} if skips else {"methods": "methods.txt"},
            failed_runs=0,
            skipped_runs=skips,
        )
    )
    monkeypatch.setattr(processed_hb_pipeline, "run_processed_hb", runner)
    assert cli.cmd_run(args) == skips
    assert runner.call_args.kwargs["record_pair_ids"] == ["pair"]
    assert ("methods.txt" in capsys.readouterr().out) == (skips == 0)


def test_failure_and_report_paths_are_propagated(tmp_path, monkeypatch, capsys):
    from fnirs_flow.application import execution_use_cases
    from fnirs_flow.exporters import package_importer

    summary = tmp_path / "logs" / "execution_summary.json"
    methods = tmp_path / "derivatives" / "reports" / "methods.txt"
    for path in (summary, methods):
        path.parent.mkdir(parents=True)
        path.touch()
    (tmp_path / "data_manifest.json").write_text("{}")
    args = Namespace(plan_dir=str(tmp_path), outdir=str(tmp_path), package_dir=str(tmp_path), data_root="data")
    stats = dict(
        attempt_id="trial",
        total_runs=1,
        successful_runs=0,
        skipped_runs=0,
        failed_runs=1,
        failure_ids=["missing-input"],
        reports=[str(methods)],
    )
    failed = SimpleNamespace(
        run_id="record",
        status="failed",
        atom_results=[SimpleNamespace(error=None), SimpleNamespace(error="bad wavelengths")],
    )
    result = SimpleNamespace(**stats, run_results=[failed])
    monkeypatch.setattr(execution_use_cases, "execute_compiled_project", lambda request: result)
    assert cli.cmd_run(args) == 1
    text = capsys.readouterr().out
    assert all(s in text for s in ["missing-input", "bad wavelengths", str(summary), str(methods)])
    monkeypatch.setattr(package_importer, "rerun_package", lambda **kw: {**stats, "reports": []})
    assert cli.cmd_rerun(args) == 1
    assert "missing-input" in capsys.readouterr().out
    relink = Mock(side_effect=[dict(missing_paths=["run"], data_root="data"), dict(missing_paths=[], data_root="data")])
    monkeypatch.setattr(package_importer, "relink_package_data", relink)
    assert cli.cmd_relink_data(args) == 1
    assert cli.cmd_relink_data(args) == 0


@pytest.mark.parametrize("target", ["homer3", "analyzir"])
def test_unknown_functions_are_reported_not_silently_mapped(target, tmp_path, capsys):
    steps = tmp_path / "steps.json"
    steps.write_text('[{"func":"unmappedProcedure"}]')
    args = Namespace(
        source=steps, outdir=tmp_path, atoms_json=steps, filename="analysis.R", data_path="", output_dir=""
    )
    assert getattr(cli, f"cmd_import_{target}")(args) == 0
    assert "unmappedProcedure" in capsys.readouterr().out
    assert json.loads((tmp_path / "imported_atoms.json").read_text()) == []
    steps.write_text('[{"atom_type":"UnknownAtom"}]')
    assert getattr(cli, f"cmd_export_{target}")(args) == 0
    assert "UnknownAtom" in capsys.readouterr().out


def plan(approval=True):
    requirement = dict(
        package=dict(distribution="demo", import_name="demo", version_specifier=">=1", source="local"),
        profile_id="offline",
        status="missing",
        error_message="not available",
    )
    return DependencyPlan.model_validate(
        dict(
            plan_id="offline-check",
            flow_id="analysis",
            revision=3,
            requires_user_approval=approval,
            requirements=[
                requirement,
                {**requirement, "status": "satisfied", "installed_version": "1", "error_message": None},
            ],
            affected_atoms={"offline": ["read"]},
        )
    )


@pytest.mark.parametrize("approval", [False, True])
def test_dependency_plan_persists_requirements(tmp_path, monkeypatch, capsys, approval):
    from fnirs_flow.application import flow_use_cases
    from fnirs_flow.dependencies import resolver

    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "execution_dag.json").write_text("{}")
    source = tmp_path / "analysis.json"
    source.write_text("{}")
    expected = plan(approval)
    monkeypatch.setattr(flow_use_cases, "compile_flow_payload", lambda flow, path: SimpleNamespace(outdir=path))
    monkeypatch.setattr(resolver, "resolve_dependencies", lambda dag, flow_id: expected)
    assert cli.cmd_deps_resolve(Namespace(flow_json=source if approval else compiled)) == 0
    text = capsys.readouterr().out
    assert ("ACTION REQUIRED" in text) == approval
    assert "[MISSING]" in text and "[OK]" in text and "offline: read" in text
    assert DependencyPlan.model_validate_json((compiled / "dependency_plan.json").read_text()) == expected


def test_plan_status_and_missing_plan_do_not_trigger_install(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "compiled"
    directory.mkdir()
    other = tmp_path / "other" / "compiled"
    other.mkdir(parents=True)
    path = directory / "dependency_plan.json"
    path.write_text(plan().model_dump_json())
    args = Namespace(plan="missing", plan_id="missing")
    assert cli.cmd_deps_status(args) == cli.cmd_deps_install(args) == 1
    args.plan_id = "offline-check"
    assert cli.cmd_deps_status(args) == 0
    assert "Approved: No" in capsys.readouterr().out
    (directory / "approval_record.json").write_text('{"decision":"approved_once"}')
    assert cli.cmd_deps_status(args) == 0
    assert "approved_once" in capsys.readouterr().out


@pytest.mark.parametrize(
    "approved,required,answer,outcome",
    [
        (False, True, "n", "cancelled"),
        (False, True, "yes", "failed"),
        (False, False, "", "completed"),
        (True, True, "", "completed"),
    ],
)
def test_offline_install_lifecycle(tmp_path, monkeypatch, capsys, approved, required, answer, outcome):
    from fnirs_flow.dependencies import installer, policies

    monkeypatch.chdir(tmp_path)
    directory = tmp_path / "compiled"
    directory.mkdir()
    expected = plan(required)
    (directory / "dependency_plan.json").write_text(expected.model_dump_json())
    policy = Mock()
    policy.is_approved.return_value = approved
    runner = Mock()
    runner.install_from_plan.return_value = SimpleNamespace(
        status=outcome,
        task_id="check",
        error="unavailable" if outcome == "failed" else "",
        log_lines=["step failed"] if outcome == "failed" else [],
    )
    prompt = Mock(return_value=answer)
    monkeypatch.setattr("builtins.input", prompt)
    monkeypatch.setattr(installer, "get_installation_orchestrator", lambda: runner)
    monkeypatch.setattr(policies, "get_policy_manager", lambda: policy)
    assert cli.cmd_deps_install(Namespace(plan=expected.plan_id)) == int(outcome != "completed")
    assert prompt.called == (required and not approved)
    assert policy.approve_plan.called == (not approved and outcome != "cancelled")
    if outcome == "cancelled":
        runner.install_from_plan.assert_not_called()
    else:
        received, record = runner.install_from_plan.call_args.args
        assert received == expected and record.plan_revision == 3
    assert ("step failed" in capsys.readouterr().out) == (outcome == "failed")


def test_environment_lookup_uses_both_ids(monkeypatch, capsys):
    from fnirs_flow.dependencies import installer

    manager = Mock()
    manager.list_environments.side_effect = [
        [],
        [
            dict(environment_id="a/1", path="local", status="ok"),
            dict(environment_id="a/2", path="tmp", status="ok", created_at="today"),
        ],
    ]
    manager.remove_environment.side_effect = [True, False]
    monkeypatch.setattr(installer, "get_installation_orchestrator", lambda: manager)
    assert cli.cmd_deps_env_list(Namespace()) == 0
    assert "No dependency" in capsys.readouterr().out
    assert cli.cmd_deps_env_list(Namespace()) == 0
    assert "today" in capsys.readouterr().out
    assert cli.cmd_deps_env_remove(Namespace(environment_id="a")) == 1
    manager.remove_environment.assert_not_called()
    for expected in (0, 1):
        assert cli.cmd_deps_env_remove(Namespace(environment_id="a/2")) == expected
        manager.remove_environment.assert_called_with("a", "2")


def test_backend_information_handles_partial_capabilities(monkeypatch, capsys):
    from fnirs_flow.adapters import backend_registry

    backends = {
        "none": object(),
        "unknown": SimpleNamespace(capabilities=None),
        "empty": SimpleNamespace(capabilities={}),
        "local": SimpleNamespace(
            capabilities=dict(version="1.2", supported_operations=["optical_density"], limitations=["continuous only"])
        ),
    }
    registry = SimpleNamespace(list_all=backends.keys, get=backends.get, is_available=lambda name: True)
    monkeypatch.setattr(backend_registry, "get_registry", lambda: registry)
    assert cli.cmd_backends(Namespace()) == 0
    text = capsys.readouterr().out
    assert all(value in text for value in ("Version: 1.2", "Version: unknown", "optical_density", "continuous only"))


def test_webui_modes_and_teardown_without_starting_servers(tmp_path, monkeypatch):
    import subprocess

    uvicorn = pytest.importorskip("uvicorn")
    from fnirs_flow import settings
    from fnirs_flow.api import app as app_module

    assert app_module is not None
    monkeypatch.setattr(settings, "settings", SimpleNamespace(api_key=""))
    monkeypatch.setattr(cli, "__file__", str(tmp_path / "fnirs_flow" / "cli_commands.py"))
    server, proc, install = Mock(), Mock(), Mock()
    monkeypatch.setattr(uvicorn, "run", server)
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    monkeypatch.setattr(subprocess, "run", install)
    args = Namespace(host="0.0.0.0", port=8888, dev=False)
    assert cli.cmd_webui(args) == 1
    args.host = "localhost"
    monkeypatch.setattr(cli, "_packaged_webui_ready", lambda: False)
    assert cli.cmd_webui(args) == 1
    server.assert_not_called()
    monkeypatch.setattr(cli, "_packaged_webui_ready", lambda: True)
    assert cli.cmd_webui(args) == 0
    args.host = "::1"
    args.dev = True
    with pytest.raises(RuntimeError, match="unavailable"):
        cli.cmd_webui(args)
    webui = tmp_path / "webui"
    webui.mkdir()
    assert cli.cmd_webui(args) == 0
    (webui / "node_modules").mkdir()
    assert cli.cmd_webui(args) == 0
    install.assert_called_once_with(["npm", "install"], cwd=webui, check=True)
    assert server.call_count == 3
    assert proc.terminate.call_count == proc.wait.call_count == 2


def test_export_and_acceptance_report_fail_closed(tmp_path, monkeypatch, capsys):
    from fnirs_flow.execution import processed_hb_acceptance

    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "plan.json").write_text("{}")
    assert cli.cmd_export(Namespace(plan_dir=tmp_path, profile="unsupported")) == 1
    acceptance = tmp_path / "acceptance.json"
    acceptance.write_text(json.dumps(dict(status="blocked", release_ready=False, blocked=[dict(reason_code="no_qc")])))
    monkeypatch.setattr(processed_hb_acceptance, "write_processed_hb_acceptance_report", lambda *a, **kw: acceptance)
    args = Namespace(project_dir=tmp_path, output=acceptance, frozen_root=None, package_path=None)
    assert cli.cmd_processed_hb_acceptance(args) == 2
    assert "no_qc" in capsys.readouterr().out


def test_vas_execution_records_optional_thresholds(tmp_path, monkeypatch):
    import hashlib

    from fnirs_flow import processed_hb

    path = tmp_path / "input.json"
    args = Namespace(
        input=path,
        inner_folds=2,
        n_permutations=7,
        n_bootstrap=11,
        random_seed=17,
        modality_pca_variance=0.95,
        feature_selection_k=2,
        minimum_gain_mae=0.0,
        gain_alpha=0.05,
        outdir=tmp_path,
    )
    path.write_text("[]")
    assert cli.cmd_run_continuous_vas(args) == 1
    path.write_text("{}")
    runner = Mock(return_value=dict(model_ids=["M0"], config_hash="test"))
    monkeypatch.setattr(processed_hb, "run_continuous_vas_models", runner)
    assert cli.cmd_run_continuous_vas(args) == 0
    params = runner.call_args.kwargs
    assert params["input_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "--minimum-gain-mae 0.0" in params["execution_command"]
    assert params["gain_alpha"] == 0.05 and params["feature_selection_k"] == 2


def test_draft_stdout_is_parseable_json(monkeypatch, capsys):
    from fnirs_flow.ai import draft_generator

    expected = {"conditions": ["test", "control"]}
    generate = Mock(return_value=expected)
    monkeypatch.setattr(draft_generator, "generate_draft_flow", generate)
    args = Namespace(scenario="test", name="", conditions="test,control", output=None, model=None, format="snirf")
    assert cli.cmd_generate_draft(args) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert generate.call_args.kwargs["conditions"] == expected["conditions"]
