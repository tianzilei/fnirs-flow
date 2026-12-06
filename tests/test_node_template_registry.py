"""Registry-completeness regressions for node templates."""

from __future__ import annotations

from fnirs_flow.registry.node_templates import ALL_NODE_TEMPLATES, PROCESSED_HB_V130_TEMPLATES


def test_processed_hb_v130_templates_survive_registry_rebuild():
    registered = {template.template_id for template in ALL_NODE_TEMPLATES}
    expected = {template.template_id for template in PROCESSED_HB_V130_TEMPLATES}

    assert expected <= registered


def test_registry_template_ids_are_unique():
    ids = [template.template_id for template in ALL_NODE_TEMPLATES]

    assert len(ids) == len(set(ids))


def test_multi_site_harmonization_template_uses_multi_site_atom_type():
    """ComBat must not masquerade as short-channel regression."""
    templates = {template.template_id: template for template in ALL_NODE_TEMPLATES}
    combat = templates["combat_harmonization"]

    assert combat.atom_type == "multi_site_harmonization"
    assert combat.operation == "combat_harmonization"
    assert not any(
        template.atom_type == "short_channel_regression" and template.operation == "combat_harmonization"
        for template in ALL_NODE_TEMPLATES
    )


def test_event_reconstruction_template_is_registered_for_real_world_drafts():
    templates = {template.template_id: template for template in ALL_NODE_TEMPLATES}
    template = templates["event_reconstruction"]

    assert template.atom_type == "event_reconstruction"
    assert any(port.name == "raw_data" and port.direction == "in" for port in template.ports)
    assert any(port.name == "events" and port.direction == "out" for port in template.ports)
