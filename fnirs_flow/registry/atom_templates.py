"""MethodAtom templates: the MethodAtom-first interface to node templates.

This module re-exports all built-in templates from node_templates.py
with MethodAtom-first naming. New code should import from this module.

Legacy imports from fnirs_flow.registry.node_templates continue to work
but are discouraged for new code.
"""

from __future__ import annotations

from threading import RLock

from fnirs_flow.flow.canonical_json import canonical_json_bytes
from fnirs_flow.registry import methodatom_library
from fnirs_flow.registry.node_library import MethodAtomLibrary, MethodAtomTemplate

# Re-export all templates with MethodAtom-first naming
from fnirs_flow.registry.node_templates import (
    ALL_NODE_TEMPLATES as ALL_ATOM_TEMPLATES,
)
from fnirs_flow.settings import settings

HANDWRITTEN_ATOM_TEMPLATES = list(ALL_ATOM_TEMPLATES)
LITERATURE_METHOD_ATOM_TEMPLATES = methodatom_library.LITERATURE_METHOD_ATOM_TEMPLATES
ALL_ATOM_TEMPLATES = [*HANDWRITTEN_ATOM_TEMPLATES, *LITERATURE_METHOD_ATOM_TEMPLATES]

# Aliases for clarity
ALL_METHOD_ATOM_TEMPLATES = ALL_ATOM_TEMPLATES
LOCAL_METHOD_ATOM_TEMPLATES: list[MethodAtomTemplate] = []
_LOCAL_LIBRARY_STATE: dict[str, object] | None = None
_LOCAL_LIBRARY_ERRORS: list[str] = []

# A shared dispatcher alone is insufficient: for example, notch and band-pass
# filters use the same dispatcher but represent different methods.
_EVIDENCE_VARIANTS = {
    "optical_density": ("atom_optical_density",),
    "short_channel_regression": ("atom_short_channel_regression",),
    "first_level_glm": ("atom_first_level_glm",),
    "multiple_comparison_correction": ("atom_multiple_comparison_correction",),
    "combat_harmonization": ("atom_combat_harmonization",),
    "beer_lambert_law": ("atom_mbll_conversion",),
    "block_averaging": ("atom_block_average",),
    "graph_theory": ("atom_graph_theory_metrics",),
    "connectivity_analysis": ("atom_resting_connectivity",),
}
_SELECTABLE_VARIANTS = {
    "snirf_reader": ("cedalion_snirf_reader", "atom_hardware_import"),
    "optical_density": ("cedalion_optical_density",),
    "beer_lambert_law": ("cedalion_beer_lambert",),
    "bandpass_filter": ("atom_bandpass_filter",),
    "feature_extraction": ("atom_ml_feature_extraction",),
}


def _merge_compatible_operation_templates(
    templates: list[MethodAtomTemplate],
) -> tuple[list[MethodAtomTemplate], dict[str, str]]:
    """Fold evidence variants into canonical templates without losing evidence.

    Only same-category, same-operation templates without backend bindings are
    merged. Backend-specific templates remain separate because selecting a
    backend is executable policy, not a presentation duplicate.
    """
    descriptive_fields = {"template_id", "name", "description", "reference", "tags", "evidence_refs"}
    consolidated: list[MethodAtomTemplate] = []
    canonical_by_operation: dict[tuple[str, object], int] = {}
    merged_ids: dict[str, str] = {}
    for source in templates:
        template = source.model_copy(deep=True)
        operation = str(template.operation or template.atom_type)
        key = (operation, template.category)
        canonical_index = canonical_by_operation.get(key)
        if canonical_index is None or template.backend_binding is not None or template.origin.value == "imported":
            canonical_by_operation.setdefault(key, len(consolidated))
            consolidated.append(template)
            continue
        canonical = consolidated[canonical_index]
        if canonical.backend_binding is not None:
            consolidated.append(template)
            continue
        # A matching operation cannot substitute for the template contract.
        canonical_definition = canonical.model_dump(mode="json", exclude=descriptive_fields)
        canonical_metadata = canonical_definition["metadata"]
        for field in ("merged_template_variants", "merged_template_ids"):
            canonical_metadata.pop(field, None)
        variant_definition = template.model_dump(mode="json", exclude=descriptive_fields)
        if canonical_json_bytes(canonical_definition) != canonical_json_bytes(variant_definition):
            consolidated.append(template)
            continue
        # Preserve a complete definition snapshot for evidence/audit views.
        variants = list(canonical.metadata.get("merged_template_variants", []))
        variants.append(template.model_dump(mode="json", by_alias=True, exclude_none=True))
        canonical.metadata["merged_template_variants"] = variants
        canonical.metadata.setdefault("merged_template_ids", []).append(template.template_id)
        canonical.evidence_refs = list(dict.fromkeys([*canonical.evidence_refs, *template.evidence_refs]))
        canonical.tags = list(dict.fromkeys([*canonical.tags, *template.tags]))
        merged_ids[template.template_id] = canonical.template_id
    return consolidated, merged_ids


def method_atom_catalog(
    templates: list[MethodAtomTemplate],
) -> tuple[list[MethodAtomTemplate], dict[str, str], dict[str, tuple[str, ...]]]:
    """Project the registry into one catalog entry per method with known variants."""
    consolidated, aliases = _merge_compatible_operation_templates(templates)
    by_id = {template.template_id: template for template in consolidated}
    selectable = {}
    for template_id in dict.fromkeys([*_EVIDENCE_VARIANTS, *_SELECTABLE_VARIANTS]):
        primary = by_id.get(template_id)
        if primary is None:
            continue
        evidence_ids = tuple(item for item in _EVIDENCE_VARIANTS.get(template_id, ()) if item in by_id)
        variant_ids = tuple(item for item in _SELECTABLE_VARIANTS.get(template_id, ()) if item in by_id)
        if variant_ids:
            selectable[template_id] = variant_ids
        aliases.update(dict.fromkeys(evidence_ids, template_id))
        if evidence_ids or variant_ids:
            primary.evidence_refs = list(dict.fromkeys([
                *primary.evidence_refs,
                *(ref for item in (*evidence_ids, *variant_ids) for ref in by_id[item].evidence_refs),
            ]))
            primary.metadata["evidence_template_ids"] = [
                item for item in (*evidence_ids, *variant_ids) if by_id[item].evidence_refs
            ]
    # A local preset using an existing operation belongs under its method.
    # Keep each declaration addressable by its own ID for saved Flows.
    hidden = set(aliases) | {item for items in selectable.values() for item in items}
    primary_ids: dict[tuple[object, str], str] = {}
    for template in consolidated:
        if template.template_id in hidden:
            continue
        key = (template.category, template.operation or template.atom_type)
        primary_id = primary_ids.setdefault(key, template.template_id)
        if template.origin.value == "imported" and template.template_id != primary_id:
            selectable[primary_id] = (*selectable.get(primary_id, ()), template.template_id)
    return consolidated, aliases, selectable


_catalog_lock = RLock()


def refresh_method_atom_templates(
    *,
    force: bool = False,
    write_state: bool = True,
    local_atom_dir: str | None = None,
) -> dict[str, object]:
    """Publish a consistent snapshot even when imports and readers overlap."""
    with _catalog_lock:
        return _refresh_templates(force=force, write_state=write_state, local_atom_dir=local_atom_dir)


def _refresh_templates(
    *,
    force: bool = False,
    write_state: bool = True,
    local_atom_dir: str | None = None,
) -> dict[str, object]:
    """Refresh literature-derived built-in templates if bundled CSVs changed."""
    global LITERATURE_METHOD_ATOM_TEMPLATES, ALL_METHOD_ATOM_TEMPLATES, _LOCAL_LIBRARY_STATE

    from fnirs_flow.registry.local_atoms import (
        discover_local_method_atom_templates,
        local_atom_library_state,
    )

    state = methodatom_library.ensure_literature_method_atom_templates_current(
        force=force,
        write_state=write_state,
    )
    LITERATURE_METHOD_ATOM_TEMPLATES = methodatom_library.LITERATURE_METHOD_ATOM_TEMPLATES
    configured_local_atom_dir = local_atom_dir or str(settings.local_atom_dir)
    local_state = local_atom_library_state(configured_local_atom_dir)
    local_changed = force or local_state != _LOCAL_LIBRARY_STATE
    local_errors: list[str] = []
    if local_changed:
        local_discovery = discover_local_method_atom_templates(configured_local_atom_dir)
        if local_discovery.errors:
            local_errors = list(local_discovery.errors)
        local_templates: list[MethodAtomTemplate] = []
        reserved_ids = {
            template.template_id
            for template in [*HANDWRITTEN_ATOM_TEMPLATES, *LITERATURE_METHOD_ATOM_TEMPLATES]
        }
        for template in local_discovery.templates:
            if template.template_id in reserved_ids:
                local_errors.append(
                    f"{template.metadata.get('local_atom_file', '<local>')}: "
                    f"template_id {template.template_id!r} conflicts with a bundled Atom"
                )
                continue
            if any(item.template_id == template.template_id for item in local_templates):
                local_errors.append(
                    f"{template.metadata.get('local_atom_file', '<local>')}: "
                    f"duplicate local template_id {template.template_id!r}"
                )
                continue
            local_templates.append(template)
        # Always publish the successfully parsed subset: a single broken file
        # must not keep stale templates (or hide the valid ones) after an edit.
        LOCAL_METHOD_ATOM_TEMPLATES[:] = local_templates
        _LOCAL_LIBRARY_ERRORS[:] = local_errors
        _LOCAL_LIBRARY_STATE = local_state
    raw_combined = [
        *HANDWRITTEN_ATOM_TEMPLATES,
        *LITERATURE_METHOD_ATOM_TEMPLATES,
        *LOCAL_METHOD_ATOM_TEMPLATES,
    ]
    _, merged_template_ids, _ = method_atom_catalog(raw_combined)
    combined = [template.model_copy(deep=True) for template in raw_combined]
    operation_groups: dict[str, list[str]] = {}
    for template in combined:
        operation_groups.setdefault(str(template.operation or template.atom_type), []).append(template.template_id)
    for template in combined:
        group = operation_groups[str(template.operation or template.atom_type)]
        if len(group) > 1:
            template.metadata.setdefault("operation_group", group)
    # Registration is the composition gate: collisions across handwritten and
    # literature-derived sources fail loudly instead of silently shadowing.
    validation_library = MethodAtomLibrary()
    validation_library.register_many(combined)
    ALL_ATOM_TEMPLATES[:] = combined
    ALL_METHOD_ATOM_TEMPLATES = ALL_ATOM_TEMPLATES
    return {
        **state,
        "handwritten_templates": len(HANDWRITTEN_ATOM_TEMPLATES),
        "local_templates": len(LOCAL_METHOD_ATOM_TEMPLATES),
        "local_changed": local_changed,
        "local_errors": list(_LOCAL_LIBRARY_ERRORS),
        "source_templates": len(raw_combined),
        "merged_templates": len(merged_template_ids),
        "merged_template_ids": merged_template_ids,
        **local_state,
        "total_templates": len(ALL_METHOD_ATOM_TEMPLATES),
    }


def create_method_atom_library() -> MethodAtomLibrary:
    """Create a MethodAtomLibrary with all built-in atom templates."""
    with _catalog_lock:
        refresh_method_atom_templates()
        library = MethodAtomLibrary()
        library.register_many(ALL_METHOD_ATOM_TEMPLATES)
    return library
