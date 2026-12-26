"""Exercise the local staging and publication contract with pip replaced at the process boundary."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from fnirs_flow.dependencies import installer as mod
from fnirs_flow.dependencies.environment_manager import EnvironmentManager
from fnirs_flow.dependencies.models import ApprovalRecord, DependencyPlan, InstallPolicy, PlanStatus, RequirementStatus
from fnirs_flow.dependencies.policies import InstallPolicyManager
from tests.test_dependency_evidence import req


@pytest.fixture
def state(tmp_path, monkeypatch):
    manager = EnvironmentManager(tmp_path / "cache")
    policy = InstallPolicyManager()
    monkeypatch.setattr(mod, "get_policy_manager", lambda: policy)
    installer = mod.DependencyInstaller(manager)
    plan = DependencyPlan(plan_id="experiment", flow_id="study", requirements=[req(RequirementStatus.MISSING)])
    approval = ApprovalRecord(plan_id="experiment", plan_revision=1, decision=InstallPolicy.APPROVED_ONCE)
    policy.approve_plan("experiment:1")
    return SimpleNamespace(manager=manager, policy=policy, installer=installer, plan=plan, approval=approval)


def simulate(state, monkeypatch, case):
    calls = []

    def pip(cmd, **kwargs):
        assert isinstance(cmd, list) and cmd[1:3] == ["-m", "pip"]
        calls.append(cmd)
        if "install" in cmd:
            target = Path(cmd[cmd.index("--target") + 1])
            if case == "timeout":
                raise mod.subprocess.TimeoutExpired(cmd, 600)
            if case == "install":
                return SimpleNamespace(returncode=1, stderr="password=private")
            if case == "last_cancel":
                state.installer.cancel(state.installer.list_tasks()[0].task_id)
            version = "1.2" if case == "version" else "2.2"
            meta = target / f"test-{version}.dist-info"
            meta.mkdir(parents=True)
            (meta / "METADATA").write_text(f"Metadata-Version: 2.1\nName: test\nVersion: {version}\n")
            if case != "missing":
                (target / "test.py").write_text("answer=42")
            return SimpleNamespace(returncode=0)
        assert cmd[3:5] == ["freeze", "--path"]
        if case == "freeze":
            return SimpleNamespace(returncode=1, stderr="token=private")
        if case == "exception":
            raise OSError("password=private")
        return SimpleNamespace(returncode=0, stdout="test==2.2\n")

    monkeypatch.setattr(mod, "subprocess", SimpleNamespace(run=pip, TimeoutExpired=mod.subprocess.TimeoutExpired))
    return calls


@pytest.mark.parametrize(
    "source,spec,arg",
    [
        ("pypi://test", ">=2.0", "test>=2.0"),
        ("pypi://test", "", "test"),
        (
            "git+https://github.com/ibs-lab/cedalion.git@v26.5.1",
            "",
            "git+https://github.com/ibs-lab/cedalion.git@v26.5.1",
        ),
    ],
)
def test_only_publish_the_received_files(state, monkeypatch, source, spec, arg):
    calls = simulate(state, monkeypatch, "success")
    pkg = state.plan.requirements[0].package
    pkg.source = source
    pkg.version_specifier = spec
    s = state.installer
    task = s.create_task(state.plan, state.approval)
    progress = []
    assert not s.cleanup_task(task.task_id)
    assert s.subscribe(task.task_id, lambda p: progress.append(p))
    assert s.subscribe(task.task_id, lambda p: 1 / 0)
    assert s.execute_task(task.task_id, state.plan).status == "completed"
    assert task.progress == 100 and task.completed_at and progress[0].progress == 0
    assert arg in calls[0]
    assert ".staging-revision-1" in calls[0][calls[0].index("--target") + 1]
    assert calls[1][-1] == calls[0][calls[0].index("--target") + 1]
    reopened = EnvironmentManager(state.manager.cache_root)
    orchestrator = mod.InstallationOrchestrator(reopened, s)
    result = orchestrator.check_environment("p", "revision-1")
    assert result["exists"] and result["status"] == "ready"
    assert (Path(result["path"]) / "test.py").read_text() == "answer=42"
    assert reopened.get_environment("p", "revision-1").frozen_requirements.strip() == "test==2.2"
    assert not s.cancel(task.task_id)
    assert s.cleanup_task(task.task_id)
    assert not s.cleanup_task(task.task_id) and not s.subscribe(task.task_id, progress.append)
    assert not s.cancel(task.task_id)
    with pytest.raises(ValueError, match="not found"):
        s.execute_task(task.task_id, state.plan)


@pytest.mark.parametrize(
    "case", ["install", "freeze", "timeout", "version", "missing", "exception", "publish", "cancel", "last_cancel"]
)
def test_no_ready_environment_on_failure_or_cancellation(state, monkeypatch, case):
    s = state.installer
    calls = simulate(state, monkeypatch, case)
    task = s.create_task(state.plan, state.approval)
    if case == "cancel":
        assert s.cancel(task.task_id)
    if case == "publish":
        monkeypatch.setattr(state.manager, "publish_environment", lambda *a: False)
    result = s.execute_task(task.task_id, state.plan)
    assert result.status == ("cancelled" if case.endswith("cancel") else "failed")
    assert result.completed_at and "=private" not in str(result.log_lines)
    assert not state.manager.get_environment_path("p", "revision-1").exists()
    assert not state.manager.environment_exists("p", "revision-1")
    if case == "cancel":
        assert not calls
    assert s.cleanup_task(task.task_id)


def test_approval_and_execution_must_refer_to_identical_inputs(state, monkeypatch):
    s = state.installer
    calls = simulate(state, monkeypatch, "success")
    with pytest.raises(ValueError, match="Invalid approval"):
        s.create_task(state.plan, state.approval.model_copy(update={"decision": InstallPolicy.NEVER}))
    state.policy.reject_plan("experiment:1")
    with pytest.raises(ValueError, match="not approved"):
        s.create_task(state.plan, state.approval)
    state.policy.approve_plan("experiment:1")
    task = s.create_task(state.plan, state.approval)
    state.plan.requirements[0].package.version_specifier = "==1"
    with pytest.raises(ValueError, match="changed"):
        s.execute_task(task.task_id, state.plan)
    assert not calls


def test_ready_environment_or_concurrent_update_must_not_be_mutated(state, monkeypatch):
    calls = simulate(state, monkeypatch, "success")
    s = state.installer
    mgr = state.manager
    with mgr.get_lock("p", "revision-1"):
        task = s.create_task(state.plan, state.approval)
        assert s.execute_task(task.task_id, state.plan).status == "failed"
    mgr.create_environment("p", "revision-1")
    mgr.publish_environment("p", "revision-1")
    state.policy.approve_plan("experiment:1")
    again = s.create_task(state.plan, state.approval)
    assert task.task_id != again.task_id
    assert s.execute_task(again.task_id, state.plan).status == "failed"
    assert not calls and mgr.environment_exists("p", "revision-1")


def test_invalid_plans_and_sanitized_logs(state):
    s = state.installer
    for plan in [
        state.plan.model_copy(update=dict(requirements=[])),
        state.plan.model_copy(update=dict(status=PlanStatus.BLOCKED)),
    ]:
        assert not s.validate_approval(plan, state.approval)[0]
    state.plan.requirements[0].package.source = ""
    assert not s.validate_approval(state.plan, state.approval)[0]
    assert s._sanitize_command(["--client-cert", "certificate", "password=private", "normal"]) == [
        "--client-cert",
        "***",
        "***",
        "normal",
    ]


def test_orchestrator_uses_one_manager(state, monkeypatch):
    monkeypatch.setattr(mod, "_orchestrator", None)
    monkeypatch.setattr(mod, "get_environment_manager", lambda: state.manager)
    one = mod.get_installation_orchestrator()
    assert one is mod.get_installation_orchestrator()
    assert one.check_environment("p", "revision-1") == {"exists": False, "status": "not_found"}


def test_cancellation_in_subscriber_precedes_subprocess(state, monkeypatch):
    calls = simulate(state, monkeypatch, "success")
    installer = state.installer
    task = installer.create_task(state.plan, state.approval)

    def cancel_on_start(event):
        if event.status == mod.InstallerStatus.INSTALLING:
            installer.cancel(task.task_id)

    installer.subscribe(task.task_id, cancel_on_start)
    assert installer.execute_task(task.task_id, state.plan).status == "cancelled"
    assert not calls
    pkg = state.plan.requirements[0].package.model_copy(update={"source": "unknown"})
    with pytest.raises(ValueError, match="source"):
        installer._install_package(pkg, state.manager.cache_root, task)


def test_one_approval_cannot_start_two_tasks(state):
    s = state.installer
    task = s.create_task(state.plan, state.approval)
    with pytest.raises(ValueError, match="not approved"):
        s.create_task(state.plan, state.approval)
    assert s.list_tasks() == [task]
