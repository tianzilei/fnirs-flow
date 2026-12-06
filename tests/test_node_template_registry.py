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
