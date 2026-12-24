"""Load built-in MethodAtom definitions and retain legacy template exports."""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

from fnirs_flow.flow.atoms import AtomPort as AtomPort
from fnirs_flow.flow.atoms import BackendBinding as BackendBinding
from fnirs_flow.flow.atoms import MethodAtomCategory as MethodAtomCategory
from fnirs_flow.flow.model_parameters import supported_options
from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_METHODS as SHORT_CHANNEL_METHODS
from fnirs_flow.flow.operation_parameters import SHORT_CHANNEL_THRESHOLD_M as SHORT_CHANNEL_THRESHOLD_M
from fnirs_flow.flow.operation_parameters import TASK_HRF_MODELS as TASK_HRF_MODELS
from fnirs_flow.registry.acquisition_templates import ACQUISITION_TEMPLATES
from fnirs_flow.registry.meta_templates import META_TEMPLATES
from fnirs_flow.registry.node_library import MethodAtomTemplate
from fnirs_flow.registry.node_library import discover_method_atom_templates as discover_method_atom_templates


def _load_resource(name: str) -> dict[str, Any]:
    resource = files("fnirs_flow.resources").joinpath("registry").joinpath(name)
    return dict(json.loads(resource.read_text(encoding="utf-8")))


_common = _load_resource("common_parameters.json")
COMMON_PARAMETER_OPTIONS: dict[str, list[Any]] = _common["options"]
COMMON_PARAMETER_SPECS: dict[str, dict[str, Any]] = _common["specs"]
OPTIONAL_PARAMETERS_BY_TEMPLATE: dict[str, list[str]] = _common["optional_by_template"]
PROBABILITY_PARAMETER_NAMES = set(_common["probability_names"])
POSITIVE_INTEGER_NAME_PARTS = tuple(_common["positive_integer_name_parts"])
del _common


def infer_common_parameter_spec(name: str, value: object) -> dict[str, object]:
    if isinstance(value, bool):
        return {"type": "boolean", "control": "checkbox"}
    if isinstance(value, int | float) and not isinstance(value, bool):
        spec: dict[str, object] = {"type": "number", "control": "number"}
        normalized_name = name.lower()
        if normalized_name in PROBABILITY_PARAMETER_NAMES:
            spec.update({"minimum": 0, "maximum": 1})
        elif (
            normalized_name.endswith(("freq", "frequency", "hz"))
            or "_freq" in normalized_name
            or "frequency_" in normalized_name
        ):
            spec["minimum"] = 0
        elif any(part in normalized_name for part in POSITIVE_INTEGER_NAME_PARTS):
            spec["minimum"] = 1
        return spec
    if (
        isinstance(value, list)
        and value
        and all(isinstance(item, int | float) and not isinstance(item, bool) for item in value)
    ):
        return {"type": "number-list", "control": "text"}
    return {"type": "text", "control": "text"}


def attach_common_parameter_options(templates: list[MethodAtomTemplate]) -> None:
    for template in templates:
        options = dict(template.parameter_options)
        specs = dict(template.parameter_specs)
        supported = supported_options(
            template.operation or template.atom_type,
            template.backend_binding.backend_id if template.backend_binding else None,
        )
        for name in template.default_config:
            if name in supported:
                options[name] = list(supported[name])
            elif name in COMMON_PARAMETER_OPTIONS:
                options.setdefault(name, COMMON_PARAMETER_OPTIONS[name])
            spec = {
                **infer_common_parameter_spec(name, template.default_config[name]),
                **COMMON_PARAMETER_SPECS.get(name, {}),
            }
            if name in options:
                spec["control"] = "select"
            specs.setdefault(name, spec)
        template.parameter_options = options
        template.parameter_specs = specs


def parameter_editor_specs(template: MethodAtomTemplate) -> dict[str, dict[str, Any]]:
    """Include input hints without changing the saved template definition."""
    specs = dict(template.parameter_specs)
    for name in OPTIONAL_PARAMETERS_BY_TEMPLATE.get(template.template_id, []):
        spec = specs.get(name, {})
        kind = spec.get("type", "text")
        if kind == "text" and isinstance(template.default_config.get(name), list):
            kind = "text-list"
        specs[name] = {"required": False, **spec, "type": kind}
    return specs


def _load_catalog() -> tuple[dict[str, MethodAtomTemplate], list[MethodAtomTemplate]]:
    catalog = _load_resource("node_templates.json")
    templates = {
        symbol: MethodAtomTemplate.model_validate(record)
        for symbol, record in catalog["templates"].items()
    }
    processed_hb = [MethodAtomTemplate.model_validate(record) for record in catalog["processed_hb_v130_templates"]]
    return templates, processed_hb


_named_templates, PROCESSED_HB_V130_TEMPLATES = _load_catalog()
# Legacy constants share the exact instances registered in the catalog.
globals().update(_named_templates)
ALL_NODE_TEMPLATES = [
    *discover_method_atom_templates(_named_templates),
    *ACQUISITION_TEMPLATES,
    *META_TEMPLATES,
    *PROCESSED_HB_V130_TEMPLATES,
]
attach_common_parameter_options(ALL_NODE_TEMPLATES)
