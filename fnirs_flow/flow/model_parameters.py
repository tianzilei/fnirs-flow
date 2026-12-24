"""Model constraints shared by the compiler and direct registry calls."""

from typing import Any

_CLASSIFIERS = ("svm", "lda", "decision_tree")
FIXED_MOTION_METHODS = ("tddr", "wavelet", "spline", "ica", "pca", "cbsi")


def supported_options(operation: str, backend_id: str | None = None) -> dict[str, tuple[str, ...]]:
    """Expose choices supported by this handler, independent of other templates' defaults."""
    if operation in _CLASSIFIERS or operation in ("ml_model", "cross_validation"):
        return {
            "model_type": (operation,) if operation in _CLASSIFIERS else _CLASSIFIERS,
            "split_strategy": ("subject_wise",),
        }
    if operation == "iss_reader":
        return {"data_type": ("frequency_domain",)}
    if operation == "nuisance_glm":
        # Existing flows use canonical as a marker for a pre-built design.
        return {"hrf_model": ("canonical",)}
    if operation == "wtc":
        return {"mother_wavelet": ("morlet",)}
    if operation == "inter_brain_connectivity":
        return {"level": ("dyad",)}
    if operation == "linear_mixed_effects_glm":
        return {"covariance_structure": ("unstructured",)}
    if backend_id == "cedalion" and operation == "optical_density":
        return {"nonpositive_policy": ("nan", "raise")}
    if backend_id == "cedalion" and operation == "beer_lambert_law":
        return {"spectrum": ("prahl",)}
    if operation in FIXED_MOTION_METHODS:
        return {"method": (operation,)}
    return {}


def validate_model_parameters(
    operation: str, parameters: dict[str, Any], backend_id: str | None = None,
) -> None:
    for key, options in supported_options(operation, backend_id).items():
        if key not in parameters:
            continue
        if key == "split_strategy" and parameters[key] == "stratified" and parameters.get("groups") is None:
            # This explicit mode is only defined for independent, ungrouped observations.
            continue
        if parameters[key] not in options:
            raise ValueError(f"{operation} requires {key} in {options}, got {parameters[key]!r}")
    if operation == "site_covariate_glm":
        if type(parameters.get("site_as_covariate", True)) is not bool:
            raise ValueError("site_as_covariate must be a boolean")
        if parameters.get("coding", "dummy") not in ("dummy", "effect", "helmert"):
            raise ValueError("Site coding must be dummy, effect or helmert")
    if operation == "linear_mixed_effects_glm":
        for name in ("random_intercept", "random_slope", "reml"):
            if name in parameters and type(parameters[name]) is not bool:
                raise ValueError(f"{name} must be a boolean")
        if not parameters.get("random_intercept", True) and not parameters.get("random_slope", False):
            raise ValueError("Mixed models need a random intercept or random slope")
        if parameters.get("random_effects", ["site"]) != ["site"]:
            raise ValueError("The mixed model accepts one site grouping factor")
