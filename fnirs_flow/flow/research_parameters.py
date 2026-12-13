"""Shared parameter vocabulary for structured scientific inputs and the editor."""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from typing import Any

SLOTS = {
    "source_imaging_slot",
    "higher_order_network_slot",
    "exploratory_dag_slot",
    "montage_embedding_slot",
    "reference_connectivity_slot",
}
CHOICES = {"chromophore": ["hbo", "hbr"], "weighting": ["uniform", "sensitivity"]}
NUMBERS = {
    "lambda1",
    "lambda2_brain",
    "lambda2_scalp",
    "sfreq",
    "minimum_sensitivity_mm",
    "random_state",
    "voxel_volume_mm3",
    "min_separation_mm",
}
POSITIVE = {"lambda1", "sfreq", "voxel_volume_mm3"}
CONFIGURABLE_OBSERVATIONS = {
    "normative_connectome",
    "causal_morph",
    "direct_lingam",
    "dot_adjoint_sensitivity",
    "cortical_reachability",
    "scalp_pointcloud_registration",
}
STRUCTURED = {
    "spatial_priors",
    "observations",
    "thresholds",
    "frame_indices",
    "reference_ids",
    "node_names",
    "parent_graph",
    "causal_order",
    "channel_names",
    "channel_types",
    "positions_m",
    "wavelengths_nm",
    "extinction_per_mm_molar",
    "parcel_labels",
    "sample_contrast",
    "true_peak_mm",
    "region_sources",
    "mean_vertices_mm",
    "modes_mm",
    "tissues",
    "nirs_paths",
}


def parameter_specs(keys: Iterable[str]) -> dict[str, dict[str, Any]]:
    specs: dict[str, dict[str, Any]] = {}
    for key in keys:
        if key in NUMBERS:
            limit = "exclusiveMinimum" if key in POSITIVE else "minimum"
            specs[key] = {"type": "number", "control": "number", limit: 0}
            if key == "random_state":
                specs[key].update(maximum=2**32 - 1, step=1)
            if key == "lambda2_scalp":
                specs[key]["description"] = (
                    "Required if the sensitivity matrix contains any scalp columns. Zero is valid."
                )
        elif key == "alignment_id":
            specs[key] = {
                "type": "text",
                "control": "text",
                "description": "For arrays, supply the same unique recording and retained-sample ID on both branches.",
            }
        elif key == "independent_samples":
            specs[key] = {"type": "boolean", "control": "checkbox"}
        elif key in STRUCTURED:
            specs[key] = {
                "type": "text",
                "control": "text",
                "description": "JSON array, object or project file reference with array_file and sha256",
            }
        elif key in CHOICES:
            specs[key] = {"type": "text", "control": "select"}
        else:
            specs[key] = {"type": "text", "control": "path" if key.endswith("_path") else "text"}
    return specs


def typed_parameters(params: dict[str, Any]) -> dict[str, Any]:
    """Accept native Flow values or JSON from the existing text control."""
    result = {}
    for name, value in params.items():
        if value is None or isinstance(value, str) and not value.strip():
            continue
        if name in STRUCTURED and isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{name} must be valid JSON.") from exc
            if not isinstance(value, (list, dict)):
                raise ValueError(f"{name} must be a JSON array or object.")
        if name in NUMBERS:
            if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} requires a finite nonnegative number.")
            if name in POSITIVE and value == 0:
                raise ValueError(f"{name} must be strictly positive.")
            if name == "random_state" and (type(value) is not int or value >= 2**32):
                raise ValueError("random_state must be an integer between 0 and 2**32-1.")
        result[name] = value
    return result


def observation_source(atom) -> bool:
    value = atom.config.get("observations")
    return (atom.operation or atom.atom_type) in CONFIGURABLE_OBSERVATIONS and (
        value is not None and (not isinstance(value, str) or bool(value.strip()))
    )


def validate_research_config(atom, targets, upstream=None):
    op = atom.operation or atom.atom_type
    if op in CONFIGURABLE_OBSERVATIONS and observation_source(atom) == ("input_data" in targets):
        raise ValueError("Choose exactly one input_data edge or configured observations.")
    if op in {"dcm_fnirs", "sensitivity_analysis"}:
        priors = bool(atom.config.get("spatial_priors"))
        if priors and "spatial_priors" in targets:
            raise ValueError("Supply spatial_priors by edge or configuration only once.")
        if op == "dcm_fnirs":
            deterministic = atom.config.get("method") == "spm_deterministic"
            if deterministic != (priors or "spatial_priors" in targets):
                raise ValueError("Use spm_deterministic with spatial_priors or spm_prepared_fisher without priors.")
    if op not in CONFIGURABLE_OBSERVATIONS | {"dot_spatial_inverse", "mtrenirs_embedding", "pca_head_model_warping"}:
        return
    params = typed_parameters(atom.config)
    if (
        op in CONFIGURABLE_OBSERVATIONS
        and "observations" in params
        and not isinstance(params["observations"], (dict, list))
    ):
        raise ValueError("Provide observations as a JSON array or object.")
    if op == "causal_morph" and ("parent_graph" in params) != ("causal_order" in params):
        raise ValueError("Supply both parent_graph and causal_order, or omit both.")
    if op == "dot_spatial_inverse" and upstream is not None and "lambda2_scalp" not in params:
        model = typed_parameters(upstream.config).get("observations")
        if isinstance(model, dict) and isinstance(model.get("brain_mask"), list) and False in model["brain_mask"]:
            raise ValueError("lambda2_scalp is required for scalp columns.")
