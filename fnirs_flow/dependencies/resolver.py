"""Read-only dependency resolver for MethodAtom execution DAGs.

This resolver:
  - Reads static dependency profiles and DAG metadata
  - Checks package availability using importlib (no imports)
  - Validates Python version compatibility
  - Generates a DependencyPlan with structured status
  - Never triggers network activity or package installation
  - Never imports large scientific backends
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import sys
from pathlib import Path
from typing import Any

from fnirs_flow.adapters.backend_compatibility import backend_conflict
from fnirs_flow.adapters.backend_worker_profiles import worker_profiles
from fnirs_flow.dependencies.models import (
    DependencyPlan,
    DependencyProfile,
    EnvironmentAction,
    EnvironmentActionType,
    PackageRequirement,
    PlanStatus,
    RequirementStatus,
    ResolvedRequirement,
)
from fnirs_flow.execution.dag_payload import execution_atoms
from fnirs_flow.registry.dependency_profiles import (
    DependencyProfileRegistry,
    get_profile_registry,
    research_profile,
)
from fnirs_flow.settings import Settings


class DependencyResolver:
    """Read-only dependency resolver.

    Resolves dependencies for a compiled execution DAG without triggering
    any network activity, package installation, or backend imports.
    """

    def __init__(
        self,
        profile_registry: DependencyProfileRegistry | None = None,
        runtime_settings: Settings | None = None,
    ) -> None:
        self._profiles = profile_registry or get_profile_registry()
        self._workers = worker_profiles(runtime_settings or Settings.from_env())

    def resolve(
        self,
        dag: dict[str, Any],
        flow_id: str = "",
    ) -> DependencyPlan:
        """Resolve dependencies for an execution DAG.

        Args:
            dag: The execution_dag.json content
            flow_id: Optional flow identifier

        Returns:
            DependencyPlan with resolution results
        """
        plan = DependencyPlan(
            plan_id=f"depplan-{flow_id or 'unknown'}",
            flow_id=flow_id,
            status=PlanStatus.RESOLVING,
        )

        # Collect atoms and their dependency requirements
        atoms_list = execution_atoms(dag)
        requirements_by_profile: dict[str, list[PackageRequirement]] = {}
        affected_atoms: dict[str, list[str]] = {}  # profile_id -> [atom_ids]
        backend_ids: set[str] = set()

        for atom in atoms_list:
            atom_id = atom.get("atom_id", "")
            backend_id = atom.get("backend_id")
            declared_profile = atom.get("dependency_profile_id")
            if backend_id in (None, "mne_nirs"):
                # Saved DAGs from before the per-operation profiles have no dependency ID.
                declared_profile = research_profile(
                    atom.get("operation", ""), atom.get("parameters") or {},
                ) or declared_profile

            if not backend_id and not declared_profile:
                continue

            # Find the dependency profile for this backend
            profile = (self._profiles.get(declared_profile) if declared_profile
                       else self._profiles.get_by_backend(str(backend_id or "")))
            if profile is None:
                plan.warnings.append(
                    f"No dependency profile found for backend '{backend_id}' "
                    f"(atom '{atom_id}')"
                )
                continue

            # Track affected atoms
            backend_ids.add(profile.backend_id)
            if profile.profile_id not in affected_atoms:
                affected_atoms[profile.profile_id] = []
                requirements_by_profile[profile.profile_id] = []

            affected_atoms[profile.profile_id].append(atom_id)
            requirements_by_profile[profile.profile_id].extend(profile.packages)

        # Deduplicate requirements per profile
        resolved_requirements: list[ResolvedRequirement] = []
        environment_actions: list[EnvironmentAction] = []
        worker_errors: list[str] = []
        prefixes = dict.fromkeys(backend_ids, Path(sys.prefix).resolve())

        for profile_id, packages in requirements_by_profile.items():
            profile = self._profiles.get(profile_id)
            if profile is None:
                continue
            worker = self._workers.get(profile.backend_id)
            metadata = None
            if worker:
                try:
                    metadata = worker.inspect((p.distribution, p.import_name) for p in packages)
                    prefixes[profile.backend_id] = Path(metadata["prefix"]).resolve()
                except ValueError as exc:
                    worker_errors.append(str(exc))
                    continue

            # Deduplicate packages
            seen_distributions: set[str] = set()
            for package in packages:
                python_version = metadata["python"] if metadata else None
                if package.python_requires and not self._check_python_version(
                    package.python_requires, python_version,
                ):
                    continue
                if package.distribution in seen_distributions:
                    continue
                seen_distributions.add(package.distribution)

                # Resolve this single requirement
                resolved = (
                    self._resolve_worker_package(package, profile, metadata)
                    if metadata else self._resolve_package(package, profile)
                )
                resolved_requirements.append(resolved)

                # Generate environment action if not satisfied
                if resolved.status != RequirementStatus.SATISFIED:
                    if worker:
                        worker_errors.append(
                            f"{profile.backend_id} worker at {worker.python}: {resolved.error_message}"
                        )
                    else:
                        action = self._create_environment_action(package, profile, resolved)
                        environment_actions.append(action)

        # Build affected atoms mapping
        affected_atoms_str: dict[str, list[str]] = {
            profile_id: atom_ids
            for profile_id, atom_ids in affected_atoms.items()
        }

        # Determine plan status
        all_satisfied = all(
            r.status == RequirementStatus.SATISFIED for r in resolved_requirements
        )
        requires_approval = not all_satisfied and len(environment_actions) > 0
        network_required = any(
            a.action_type == EnvironmentActionType.INSTALL_PACKAGE
            for a in environment_actions
        )

        plan.requirements = resolved_requirements
        plan.affected_atoms = affected_atoms_str
        plan.environment_actions = environment_actions
        plan.requires_user_approval = requires_approval
        plan.network_required = network_required
        plan.status = PlanStatus.SATISFIED if all_satisfied else PlanStatus.APPROVAL_REQUIRED
        conflict = backend_conflict(backend_ids, self._workers)
        if self._workers and {"cedalion", "mne_nirs"}.issubset(prefixes) and (
            prefixes["cedalion"] == prefixes["mne_nirs"]
        ):
            conflict = backend_conflict(backend_ids)
        if conflict or worker_errors:
            plan.status = PlanStatus.BLOCKED
            plan.requires_user_approval = False
            plan.network_required = False
            plan.environment_actions = []
            plan.warnings.extend([*([conflict] if conflict else []), *worker_errors])
        return plan

    def _resolve_worker_package(
        self, package: PackageRequirement, profile: DependencyProfile, metadata: dict[str, Any],
    ) -> ResolvedRequirement:
        version, importable = metadata["packages"][package.distribution]
        result = ResolvedRequirement(
            package=package, profile_id=profile.profile_id, installed_version=version,
            status=RequirementStatus.SATISFIED,
        )
        result.python_compatible = self._check_python_version(profile.python_requires, metadata["python"])
        if not result.python_compatible:
            result.status = RequirementStatus.INCOMPATIBLE_PYTHON
            result.error_message = f"Python {metadata['python']} does not satisfy {profile.python_requires}"
        elif version is None:
            result.status = RequirementStatus.MISSING
            result.error_message = f"Package '{package.distribution}' is not installed"
        elif not self._check_version_match(version, package.version_specifier):
            result.status = RequirementStatus.INCOMPATIBLE_VERSION
            result.error_message = f"Installed version {version} does not match {package.version_specifier}"
        elif not importable:
            result.status = RequirementStatus.BROKEN_IMPORT
            result.error_message = f"Import '{package.import_name}' not found"
        return result

    def _resolve_package(
        self,
        package: PackageRequirement,
        profile: Any,
    ) -> ResolvedRequirement:
        """Resolve a single package requirement.

        Uses importlib.metadata and importlib.util only - no actual imports.
        """
        result = ResolvedRequirement(
            package=package,
            profile_id=profile.profile_id,
            status=RequirementStatus.SATISFIED,
        )

        # Check Python version compatibility
        if not self._check_python_version(profile.python_requires):
            result.status = RequirementStatus.INCOMPATIBLE_PYTHON
            result.python_compatible = False
            result.error_message = (
                f"Python {sys.version} does not satisfy {profile.python_requires}"
            )
            return result

        # Check if distribution is installed
        try:
            version = importlib.metadata.version(package.distribution)
            result.installed_version = version

            # Check version specifier
            if not self._check_version_match(version, package.version_specifier):
                result.status = RequirementStatus.INCOMPATIBLE_VERSION
                result.error_message = (
                    f"Installed version {version} does not match "
                    f"{package.version_specifier}"
                )
                return result

        except importlib.metadata.PackageNotFoundError:
            result.status = RequirementStatus.MISSING
            result.installed_version = None
            result.error_message = (
                f"Package '{package.distribution}' is not installed"
            )
            return result

        # Check if import entry point exists
        spec = importlib.util.find_spec(package.import_name)
        if spec is None:
            result.status = RequirementStatus.BROKEN_IMPORT
            result.error_message = (
                f"Package '{package.distribution}' is installed but "
                f"import '{package.import_name}' not found"
            )
            return result

        return result

    def _check_python_version(self, python_requires: str, python_version: str | None = None) -> bool:
        """Check if current Python version satisfies the requirement."""
        if not python_requires:
            return True

        current = tuple(map(int, python_version.split("."))) if python_version else tuple(sys.version_info[:3])
        # Simple parsing for common specifiers like ">=3.11,<3.13"
        for spec in python_requires.split(","):
            spec = spec.strip()
            if spec.startswith(">="):
                min_ver = tuple(int(x) for x in spec[2:].strip().split("."))
                if current[:len(min_ver)] < min_ver:
                    return False
            elif spec.startswith("<="):
                max_ver = tuple(int(x) for x in spec[2:].strip().split("."))
                if current[:len(max_ver)] > max_ver:
                    return False
            elif spec.startswith("<"):
                max_ver = tuple(int(x) for x in spec[1:].strip().split("."))
                if current[:len(max_ver)] >= max_ver:
                    return False
            elif spec.startswith(">"):
                min_ver = tuple(int(x) for x in spec[1:].strip().split("."))
                if current[:len(min_ver)] <= min_ver:
                    return False
            elif spec.startswith("=="):
                exact = tuple(int(x) for x in spec[2:].strip().split("."))
                if current[:len(exact)] != exact:
                    return False
        return True

    def _check_version_match(self, installed: str, specifier: str) -> bool:
        """Check if installed version matches the specifier.

        Simple implementation for common specifier patterns.
        """
        if not specifier or specifier == "*":
            return True

        try:
            installed_parts = tuple(int(x) for x in installed.split("."))

            for spec in specifier.split(","):
                spec = spec.strip()
                if spec.startswith("=="):
                    required = tuple(int(x) for x in spec[2:].strip().removesuffix(".*").split("."))
                    if installed_parts[:len(required)] != required:
                        return False
                elif spec.startswith(">="):
                    required = tuple(int(x) for x in spec[2:].strip().split("."))
                    if installed_parts[:len(required)] < required:
                        return False
                elif spec.startswith("<="):
                    required = tuple(int(x) for x in spec[2:].strip().split("."))
                    if installed_parts[:len(required)] > required:
                        return False
                elif spec.startswith("<"):
                    required = tuple(int(x) for x in spec[1:].strip().split("."))
                    if installed_parts[:len(required)] >= required:
                        return False
                elif spec.startswith(">"):
                    required = tuple(int(x) for x in spec[1:].strip().split("."))
                    if installed_parts[:len(required)] <= required:
                        return False
                else:
                    return False

            return True
        except (ValueError, IndexError):
            # If we can't parse, assume incompatible (fail closed)
            return False

    def _create_environment_action(
        self,
        package: PackageRequirement,
        profile: Any,
        resolved: ResolvedRequirement,
    ) -> EnvironmentAction:
        """Create an environment action for an unsatisfied requirement."""
        if resolved.status == RequirementStatus.MISSING:
            action_type = EnvironmentActionType.INSTALL_PACKAGE
            description = f"Install {package.distribution} {package.version_specifier}"
        elif resolved.status == RequirementStatus.INCOMPATIBLE_VERSION:
            action_type = EnvironmentActionType.UPGRADE_PACKAGE
            description = (
                f"Upgrade {package.distribution} from {resolved.installed_version} "
                f"to {package.version_specifier}"
            )
        else:
            action_type = EnvironmentActionType.CHECK_CAPABILITY
            description = f"Check {package.distribution} capabilities"

        return EnvironmentAction(
            action_type=action_type,
            profile_id=profile.profile_id,
            package=package,
            target_environment=profile.environment_strategy,
            description=description,
        )


def resolve_dependencies(
    dag: dict[str, Any],
    flow_id: str = "",
    profile_registry: DependencyProfileRegistry | None = None,
) -> DependencyPlan:
    """Convenience function to resolve dependencies for a DAG.

    Args:
        dag: The execution_dag.json content
        flow_id: Optional flow identifier
        profile_registry: Optional profile registry (uses global if None)

    Returns:
        DependencyPlan with resolution results
    """
    resolver = DependencyResolver(profile_registry)
    return resolver.resolve(dag, flow_id)
