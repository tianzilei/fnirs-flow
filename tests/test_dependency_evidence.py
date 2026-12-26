"""Read-only dependency resolution against controlled distribution and worker metadata."""

import importlib.metadata
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.dependencies import probes
from fnirs_flow.dependencies import resolver as mod
from fnirs_flow.dependencies.models import (
    DependencyPlan,
    PackageRequirement,
    PlanStatus,
    ResolvedRequirement,
)
from fnirs_flow.dependencies.models import (
    RequirementStatus as Status,
)
from fnirs_flow.dependencies.module_probe import module_exists
from fnirs_flow.dependencies.policies import AllowedSource, SourceAllowlist, SourceType, get_allowlist
from fnirs_flow.dependencies.provenance import ProvenanceTracker


@pytest.mark.parametrize(
    "version,spec,required",
    [
        ("3.10.2", "<=3.10", False),
        ("3.10", "<=3.10", True),
        ("3.10.2", ">3.10", True),
        ("3.10", ">3.10", False),
        ("3.10.1", "==3.10", False),
        ("3.10.0", "==3.10", True),
        ("3.10", "==3.10.*", True),
        ("3.10.6", "!=3.10.6", False),
        ("3.11", "~=3.10.1", False),
        ("3.10.2", "~=3.10.1", True),
        ("3.13", ">=3.10,<3.13", False),
        ("3.10", ">=3.11", False),
        ("3.11", "garbage", False),
        ("3.10.0+vendor", "==3.10.0", True),
        ("3.10", ">=3.10.0", True),
        ("3.10", "", True),
        ("invalid", ">=3.11", False),
    ],
)
def test_exact_specifier_semantics(version, spec, required):
    resolver = mod.DependencyResolver()
    assert resolver._check_python_version(spec, version) is required
    assert resolver._check_version_match(version, spec) is required


def req(status):
    pkg = PackageRequirement(
        distribution="test",
        import_name="test",
        version_specifier=">=2.0",
        source="pypi://test",
        optional_for={"report"},
    )
    return ResolvedRequirement(
        package=pkg, profile_id="p", status=status, installed_version="1.2", available_capabilities={"io"}
    )


def test_dependency_diagnostics_and_roundtrip(tmp_path):
    plan = DependencyPlan(
        plan_id="p-1",
        flow_id="study",
        status=PlanStatus.APPROVAL_REQUIRED,
        requirements=[req(s) for s in Status],
        affected_atoms={"p": ["reader"], "q": ["independent"]},
    )
    report = plan.summary()
    assert report["affected_atom_count"] == 2 and report["total_requirements"] == len(Status)
    assert all(n == 1 for n in report["status_counts"].values())
    message = plan.format_user_error()
    assert "reader" in message and "independent" not in message
    assert "Python" in message and "1.2" in message and "capability" in message
    plan.requires_user_approval = True
    assert "approve" in plan.format_user_error()
    tracker = ProvenanceTracker(tmp_path)
    assert tracker.load_plan() is None and tracker.load_manifest() is None
    tracker.write_plan(plan)
    tracker.write_environment_manifest("p", "2", {"count": 4}, {"reader": "p"})
    assert tracker.load_plan() == plan
    assert tracker.load_manifest().capability_probe_results == {"count": 4}
    plan.status = PlanStatus.BLOCKED
    assert "blocked" in plan.format_user_error()
    assert not DependencyPlan(plan_id="a", flow_id="f", status=PlanStatus.SATISFIED).format_user_error()


def test_unregistered_profile_and_no_matching_version(monkeypatch):
    resolver = mod.DependencyResolver()
    missing = resolver.resolve({"atoms": [dict(dependency_profile_id="unknown", atom_id="unresolved")]})
    assert missing.status == PlanStatus.BLOCKED and not missing.is_satisfied()
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "1.0")
    plan = resolver.resolve({"atoms": [dict(backend_id="mne_nirs", atom_id="filter")]})
    assert plan.requires_user_approval and plan.network_required
    assert all(a.action_type == mod.EnvironmentActionType.UPGRADE_PACKAGE for a in plan.environment_actions)


@pytest.mark.parametrize(
    "python,version,found,status",
    [
        ("3.8", "1.12.1", True, Status.INCOMPATIBLE_PYTHON),
        ("3.12", None, False, Status.MISSING),
        ("3.12", "1.11", True, Status.INCOMPATIBLE_VERSION),
        ("3.12", "1.12.1", False, Status.BROKEN_IMPORT),
        ("3.12", "1.12.1", True, Status.SATISFIED),
    ],
)
def test_worker_failure_is_not_a_host_install_request(python, version, found, status):
    resolver = mod.DependencyResolver()

    def inspect(packages):
        info = {"mne": (version, found), "numpy": ("2.2.1", True), "mne-nirs": ("0.7.0", True)}
        return dict(packages=info, python=python, prefix=sys.prefix)

    resolver._workers = {"mne_nirs": NS(inspect=inspect, python=Path(sys.executable), environment=Path(sys.prefix))}
    atom = dict(backend_id="mne_nirs", atom_id="a")
    plan = resolver.resolve(dict(atoms=[atom]))
    assert plan.requirements[0].status == status
    assert not plan.network_required and not plan.environment_actions
    assert plan.is_satisfied() == (status == Status.SATISFIED)
    if status == Status.SATISFIED:
        conflict = resolver.resolve(dict(atoms=[atom, dict(backend_id="cedalion", atom_id="b")]))
        assert conflict.status == PlanStatus.BLOCKED


def test_module_probe_does_not_initialize_parent(monkeypatch, tmp_path):
    package = tmp_path / "never_loaded"
    package.mkdir()
    (package / "__init__.py").write_text("raise AssertionError('probe imported parent')")
    (package / "found.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    assert module_exists("never_loaded.found")
    assert not module_exists("never_loaded.found.missing")
    resolver = mod.DependencyResolver()
    profile = NS(profile_id="p", python_requires="")
    pkg = req(Status.SATISFIED).package
    pkg.import_name = "never_loaded.absent"
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2")
    assert resolver._resolve_package(pkg, profile).status == Status.BROKEN_IMPORT
    assert not probes.probe_package_availability("test", pkg.import_name)["importable"]
    assert "never_loaded" not in sys.modules
    profile.python_requires = ">=999"
    assert resolver._resolve_package(pkg, profile).status == Status.INCOMPATIBLE_PYTHON


def test_optional_backend_capabilities(monkeypatch):
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "1.2")
    monkeypatch.setattr(probes, "module_exists", lambda name: name.endswith(".io"))
    for backend in ("mne_nirs", "cedalion"):
        info = probes.probe_backend(backend)
        assert info["installed"] and info["capabilities"]["snirf_read"]
        assert not all(info["capabilities"].values())
    assert not probes.probe_backend("not-a-backend")["installed"]


@pytest.mark.parametrize(
    "suffix,accepted",
    [
        ("@v26.5.1", True),
        ("@bad", False),
        ("@c463978a799e843dfde0631500336948cbdd63ee", True),
        ("@abcd123", False),
        ("", False),
        ("-different@v26.5.1", False),
    ],
)
def test_exact_source_repository_and_reference(suffix, accepted):
    assert get_allowlist().is_allowed("git+https://github.com/ibs-lab/cedalion.git" + suffix) is accepted


def test_allowlist_overlap_and_format():
    first = AllowedSource(source_type=SourceType.GIT_TAG, url_pattern="host/owner/library", allowed_tags=["t1"])
    second = first.model_copy(update=dict(allowed_tags=["t2"]))
    local = AllowedSource(source_type=SourceType.LOCAL_WHEEL, url_pattern="local")
    allow = SourceAllowlist(sources=[local, first, second])
    assert allow.is_allowed("git+https://host/owner/library@t2")
    assert not allow.is_allowed("git+https://other/host/owner/library@t1")
    assert not get_allowlist().is_allowed("pypi://")
    assert not get_allowlist().is_allowed("pypi://invalid/name")
    first.allowed_tags.clear()
    assert not allow.is_allowed("git+https://host/owner/library")


def test_distinct_missing_distribution_and_implicit_backend(monkeypatch):
    resolver = mod.DependencyResolver()
    assert resolver.resolve(dict(atoms=[dict(backend_id="custom")])).warnings

    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", missing)
    plan = resolver.resolve(dict(atoms=[dict(backend_id="mne_nirs")]))
    assert all(r.status == Status.MISSING for r in plan.requirements)
    profile = resolver._profiles.get_by_backend("mne_nirs")
    monkeypatch.setattr(profile, "packages", [profile.packages[0]] * 2)
    assert len(resolver.resolve(dict(atoms=[dict(backend_id="mne_nirs")])).requirements) == 1
