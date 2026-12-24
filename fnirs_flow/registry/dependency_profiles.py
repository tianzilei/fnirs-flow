"""Static dependency profile registry for known backends.

This module provides trusted, pre-declared dependency profiles for
backends like Cedalion. Profiles are static and do not trigger any
network activity or package imports.
"""

from __future__ import annotations

from typing import Any

from fnirs_flow.dependencies.models import DependencyProfile, PackageRequirement

_MT_SOURCE = "git+https://github.com/microsoft/MtReNIRS.git@16c3082747b689233f123519d2590b88631afb2d"


def research_profile(operation: str, parameters: dict[str, Any]) -> str | None:
    """Only automatic parent estimation requires LiNGAM in CausalMorph."""
    if operation == "causal_morph":
        values = (parameters.get("parent_graph"), parameters.get("causal_order"))
        if all(v is not None and (not isinstance(v, str) or v.strip()) for v in values):
            return "mne-nirs-1.0"
        return "mne-causal"
    return {
        "direct_lingam": "mne-causal",
        "montage_harmonization": "mne-montage",
        "mtrenirs_embedding": "mne-embedding",
    }.get(operation) or OPTIONAL_MNE_PROFILES.get(operation)


OPTIONAL_MNE_PROFILES = {
    "mara": "mne-mara",
    "combat_harmonization": "mne-combat",
}


class DependencyProfileRegistry:
    """Registry of trusted dependency profiles.

    Profiles are registered at module load time and are purely static.
    No network activity, no package imports, no environment checks.
    """

    def __init__(self) -> None:
        self._profiles: dict[str, DependencyProfile] = {}

    def register(self, profile: DependencyProfile) -> None:
        """Register a dependency profile."""
        self._profiles[profile.profile_id] = profile

    def get(self, profile_id: str) -> DependencyProfile | None:
        """Get a profile by ID."""
        return self._profiles.get(profile_id)

    def list_all(self) -> list[DependencyProfile]:
        """List all registered profiles."""
        return list(self._profiles.values())

    def list_for_backend(self, backend_id: str) -> list[DependencyProfile]:
        """List profiles for a specific backend."""
        return [p for p in self._profiles.values() if p.backend_id == backend_id]

    def get_by_backend(self, backend_id: str) -> DependencyProfile | None:
        """Get the latest profile for a backend (first registered)."""
        for p in self._profiles.values():
            if p.backend_id == backend_id:
                return p
        return None


# Global registry instance
_registry = DependencyProfileRegistry()


def get_profile_registry() -> DependencyProfileRegistry:
    """Get the global dependency profile registry."""
    return _registry


def register_known_profiles() -> None:
    """Register all known backend dependency profiles.

    This function is called once at module load time. It only registers
    static metadata - no imports, no network, no environment checks.
    """
    # Cedalion 26.5 profile
    cedalion_profile = DependencyProfile(
        profile_id="cedalion-26.5",
        backend_id="cedalion",
        display_name="Cedalion 26.5 backend",
        python_requires=">=3.11,<3.13",
        packages=[
            PackageRequirement(
                distribution="cedalion",
                import_name="cedalion",
                version_specifier="==26.5.1",
                source="git+https://github.com/ibs-lab/cedalion.git@c463978a799e843dfde0631500336948cbdd63ee",
                integrity=None,
                optional_for=set(),
            ),
            PackageRequirement(
                distribution="mne", import_name="mne", version_specifier="==1.9.*", source="pypi://mne",
            ),
            PackageRequirement(
                distribution="numpy", import_name="numpy", version_specifier="==2.2.*", source="pypi://numpy",
            ),
        ],
        capabilities={
            "snirf_read",
            "int2od",
            "od2conc",
            "glm",
            "dot",
            "signal_decomposition",
        },
        install_source_policy="allowlisted_git_commit",
        environment_strategy="isolated_backend_env",
        probe_module="fnirs_flow.adapters.cedalion_capabilities",
    )
    _registry.register(cedalion_profile)

    # MNE-NIRS profile (lightweight, often pre-installed)
    mne_nirs_profile = DependencyProfile(
        profile_id="mne-nirs-1.0",
        backend_id="mne_nirs",
        display_name="MNE-NIRS backend",
        python_requires=">=3.10",
        packages=[
            PackageRequirement(
                distribution="mne",
                import_name="mne",
                version_specifier=">=1.12.1,<1.13",
                source="pypi://mne",
                integrity=None,
                optional_for=set(),
            ),
            PackageRequirement(
                distribution="numpy", import_name="numpy", version_specifier=">=1.26,<2.0",
                python_requires=">=3.10,<3.11", source="pypi://numpy",
            ),
            PackageRequirement(
                distribution="numpy", import_name="numpy", version_specifier=">=2.1,<3.0",
                python_requires=">=3.11", source="pypi://numpy",
            ),
            PackageRequirement(
                distribution="mne-nirs",
                import_name="mne_nirs",
                version_specifier=">=0.7,<1.0",
                source="pypi://mne-nirs",
                integrity=None,
                optional_for=set(),
            ),
        ],
        capabilities={
            "snirf_read",
            "optical_density",
            "beer_lambert_law",
            "filtering",
            "motion_correction",
            "block_averaging",
            "glm",
        },
        install_source_policy="pypi",
        environment_strategy="main_environment",
        probe_module="fnirs_flow.adapters.mne_nirs_adapter",
    )
    _registry.register(mne_nirs_profile)
    for operation, distribution, version in (
        ("mara", "csaps", "==1.3.3"),
        ("combat_harmonization", "neuroCombat", "==0.2.12"),
    ):
        package = PackageRequirement(
            distribution=distribution, import_name=distribution, version_specifier=version,
            source=f"pypi://{distribution}",
        )
        _registry.register(mne_nirs_profile.model_copy(update={
            "profile_id": OPTIONAL_MNE_PROFILES[operation],
            "display_name": f"MNE-NIRS with {distribution}",
            "packages": [*mne_nirs_profile.packages, package],
            "capabilities": mne_nirs_profile.capabilities | {operation},
        }))
    # Use the same interpreter (including configured MNE workers) as the scientific handler.
    for key, capabilities, packages in (
        ("causal", {"direct_lingam", "causal_morph"}, [
            PackageRequirement(distribution="lingam", import_name="lingam", version_specifier=">=1.9,<2",
                               source="pypi://lingam"),
        ]),
        ("montage", {"montage_harmonization"}, [
            PackageRequirement(distribution="mtrenirs-alignment", import_name="mtrenirs", version_specifier="==0.1.0",
                               source=_MT_SOURCE + "#subdirectory=alignment"),
        ]),
        ("embedding", {"mtrenirs_embedding"}, [
            PackageRequirement(distribution="mtrenirs-models", import_name="mtrenirs", version_specifier="==0.1.0",
                               source=_MT_SOURCE + "#subdirectory=models"),
            PackageRequirement(distribution="torch", import_name="torch", version_specifier=">=2.1",
                               source="pypi://torch"),
        ]),
    ):
        _registry.register(mne_nirs_profile.model_copy(update={
            "profile_id": f"mne-{key}",
            "display_name": f"MNE-NIRS with {key} dependencies",
            "packages": [*mne_nirs_profile.packages, *packages],
            "capabilities": mne_nirs_profile.capabilities | capabilities,
            "install_source_policy": "pypi" if key == "causal" else "allowlisted_git_commit",
        }))
    _registry.register(DependencyProfile(
        profile_id="nimare-0.22.1", backend_id="nimare",
        display_name="NiMARE offline reference and ROI decoding", python_requires=">=3.10",
        packages=[PackageRequirement(distribution=name, import_name=name,
                                     version_specifier=version, source=f"pypi://{name}")
                  for name, version in (("nimare", "==0.22.1"), ("nilearn", ">=0.12,<0.14"),
                                        ("pyarrow", ">=14"))],
        capabilities={"studyset_import", "text_term_annotation", "roi_analysis_selection", "roi_term_decoding"},
        install_source_policy="pypi", environment_strategy="main_environment", probe_module="nimare",
    ))
    _registry.register(DependencyProfile(
        profile_id="optical-acquisition-1", backend_id="acquisition",
        display_name="Optical acquisition and registration", python_requires=">=3.10",
        packages=[PackageRequirement(distribution=distribution, import_name=distribution,
                                     version_specifier=version, source=f"pypi://{distribution}")
                  for distribution, version in (("numpy", ">=1.24,<3"), ("scipy", ">=1.10,<2"),
                                                ("h5py", ">=3.8,<4"))],
        capabilities={"optical_acquisition", "probe_geometry", "nfri_registration", "snirf_write"},
        install_source_policy="pypi", environment_strategy="main_environment",
        probe_module="fnirs_flow.execution.acquisition_handlers",
    ))


# Register profiles at module load time
register_known_profiles()
