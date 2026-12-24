"""Dependency-free checks shared by graph validation and reference-run preflight."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

META_OPERATIONS = frozenset({
    "studyset_import", "text_term_annotation", "roi_analysis_selection", "roi_term_decoding",
})


def validate_meta_config(op: str, p: dict[str, Any], inputs: set[str]) -> None:
    def given(key: str) -> bool:
        v = p.get(key)
        return v is not None and not (isinstance(v, str) and not v.strip())

    def text(key: str) -> str:
        value = p.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Provide {key}.")
        return value.strip()

    def path(key: str) -> str:
        name = text(key)
        if ".." in Path(name).parts:
            raise ValueError(f"{key} must stay inside the project.")
        return name.lower()

    def choice(key: str, default: str, options: set[str]) -> str:
        value = p.get(key, default)
        if not isinstance(value, str) or value not in options:
            raise ValueError(f"Choose {key} from {', '.join(sorted(options))}.")
        return value

    def number(key: str, *, integer: bool = False, signed: bool = False) -> float:
        value = p.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"Provide a finite number for {key}.")
        if not signed and value <= 0:
            raise ValueError(f"{key} must be positive.")
        if integer and value != int(value):
            raise ValueError(f"{key} must be an integer.")
        return float(value)

    def require(*keys: str) -> None:
        for key in keys:
            if key not in inputs:
                raise ValueError(f"Connect the {key} input.")

    if op == "studyset_import":
        path("studyset_path")
        text("release")
        choice("space_policy", "exclude", {"exclude", "error"})
        choice("study_policy", "unique_only", {"unique_only", "first_by_id"})
        if p.get("feature_group") and not text("feature_group").strip("_"):
            raise ValueError("Provide a nonempty feature_group prefix.")
    elif op == "text_term_annotation":
        if given("text_path") == ("texts" in inputs):
            raise ValueError("Connect texts or provide text_path, exclusively.")
        if given("text_path") and not path("text_path").endswith((".csv", ".tsv")):
            raise ValueError("text_path requires a CSV or TSV file.")
        if "text_column" in p:
            text("text_column")
        choice("weighting", "tfidf", {"tfidf", "count"})
        number("min_df", integer=True)
        if number("max_df") > 1:
            raise ValueError("max_df must be at most 1.")
    elif op == "roi_analysis_selection":
        require("studyset")
        text("roi_name")
        mode = choice("roi_mode", "channel", {"channel", "sphere", "mask"})
        templates = {"mni152_2mm"}
        if mode == "channel":
            templates.add("NIRS-SPM_v4_r1_NFRI_17")
            require("registration")
            number("channel_id", integer=True)
        elif "registration" in inputs or given("channel_id"):
            raise ValueError("registration and channel_id require channel mode.")
        choice("template_id", "", templates)
        for key in ("x_mm", "y_mm", "z_mm"):
            if mode == "sphere":
                number(key, signed=True)
            elif given(key):
                raise ValueError(f"{key} requires sphere mode.")
        if mode == "mask":
            if given("radius_mm") or not path("mask_path").endswith((".nii", ".nii.gz")):
                raise ValueError("Mask mode requires a NIfTI mask_path and no radius_mm.")
        else:
            if given("mask_path"):
                raise ValueError("mask_path requires mask mode.")
            number("radius_mm")
    elif op == "roi_term_decoding":
        require("studyset", "selection", "features")
        number("frequency_threshold")
        number("min_studies", integer=True)
        if choice("inference", "descriptive", {"descriptive", "neurosynth"}) == "neurosynth":
            if number("prior") >= 1:
                raise ValueError("prior must be strictly between 0 and 1.")
            choice("correction", "", {"bh", "by", "bonferroni"})
