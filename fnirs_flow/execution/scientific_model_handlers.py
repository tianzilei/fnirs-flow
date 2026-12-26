"""GLM, machine learning, and site model handlers."""

from __future__ import annotations

from typing import Any

import numpy as np

from fnirs_flow.analysis.numerics import finite_mean
from fnirs_flow.execution.scientific_inference import (
    finite_vector,
    positive_count,
    random_seed,
)
from fnirs_flow.execution.scientific_inputs import ScientificInputs, _array
from fnirs_flow.flow.model_parameters import validate_model_parameters


def adapt_domain(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.domain_adaptation import coral_adaptation

    return coral_adaptation(raw, p)


def invert_dcm(call: ScientificInputs) -> Any:
    context = call.context
    p = call.parameters
    from fnirs_flow.execution.spm_dcm import invert_prepared_spm_dcm, invert_spm_dcm

    if "spatial_priors" in call.inputs or "spatial_priors" in p:
        if p.get("method") != "spm_deterministic":
            raise ValueError("DOT priors require spm_deterministic to rebuild SPM sensitivities.")
        priors = call.inputs.get("spatial_priors", p.get("spatial_priors"))
        return invert_spm_dcm({**p, "spatial_priors": priors, "_project_dir": context.parameters.get("_project_dir")})

    if p.get("method") == "spm_deterministic":
        raise ValueError("Use spm_deterministic with spatial_priors or spm_prepared_fisher without priors.")
    return invert_prepared_spm_dcm({**p, "_project_dir": context.parameters.get("_project_dir")})


def fit_spm_group(call: ScientificInputs) -> Any:
    context = call.context
    p = call.parameters
    from fnirs_flow.execution.nirs_spm_group import nirs_spm_group

    return nirs_spm_group({**p, "_project_dir": context.parameters.get("_project_dir")})


def harmonize_sites(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    inputs = call.inputs
    from fnirs_flow.execution.batch_harmonization import harmonize_cohort

    metadata = inputs.get("site_metadata", p.get("metadata"))
    protected = inputs.get("covariate_matrix", p.get("covariate_matrix"))
    return harmonize_cohort(raw, metadata, protected, **{key: p[key] for key in (
        "subject_ids", "fit_scope", "categorical_covariates", "continuous_covariates", "eb", "parametric",
        "mean_only", "ref_batch",
    ) if key in p})


def classify(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
    from sklearn.svm import SVC
    from sklearn.tree import DecisionTreeClassifier

    from fnirs_flow.execution.scientific_ml import evaluate_classifier

    default_model = {"lda": "lda", "decision_tree": "decision_tree"}.get(op, "svm")
    name = p.get("model_type", default_model)
    methods = {
        "svm": SVC,
        "lda": LinearDiscriminantAnalysis,
        "decision_tree": lambda: DecisionTreeClassifier(random_state=random_seed(p.get("random_state", 0))),
    }
    if name not in methods or (op in {"svm", "lda", "decision_tree"} and name != default_model):
        raise ValueError("Select the declared classifier, or svm, lda, or decision_tree for generic CV.")
    split = p.get("split_strategy")
    if split not in {None, "subject_wise", "stratified"}:
        raise ValueError("Choose subject_wise or stratified cross-validation.")
    if split == "stratified" and p.get("groups") is not None:
        raise ValueError("Use subject_wise cross-validation when subject groups are provided.")
    return evaluate_classifier(methods[name](), raw, p, require_groups=(
        op == "subject_wise_cross_validation" or split == "subject_wise"
    ))


def select_features(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.scientific_ml import checked_groups, classification_data

    if p.get("method", "anova_f") != "anova_f":
        raise ValueError("Feature selection implements the ANOVA F method.")
    x, y = classification_data(raw, p)
    groups = checked_groups(p.get("groups"), len(y))
    requested = np.asarray(p.get("train_groups"))
    train_groups = checked_groups(requested, requested.size)
    train = np.isin(groups, train_groups)
    if (
        not train.any() or train.all() or not np.isin(train_groups, groups).all()
        or np.unique(y[train]).size != np.unique(y).size
    ):
        raise ValueError("Feature selection requires explicit training groups and excludes all held-out subjects.")
    training = x[train]
    retained = np.flatnonzero(np.any(training != training[0], axis=0))
    k = positive_count(p.get("k", min(10, len(retained))), name="k")
    if k > len(retained):
        raise ValueError("k exceeds the number of varying training features.")
    training_features = training[:, retained]
    # A per-feature change of units leaves the ANOVA ratio unchanged.
    powers = np.frexp(np.max(np.abs(training_features), axis=0))[1]
    training_features = np.ldexp(training_features, -powers)
    training_features -= training_features[0].copy()
    classes = np.unique(y[train])
    n_residual = len(training_features) - len(classes)
    if n_residual <= 0:
        raise ValueError("Feature selection needs residual degrees of freedom in the training data.")
    overall = training_features.mean(axis=0)
    within = np.zeros(len(retained))
    between = np.zeros(len(retained))
    for label in classes:
        values = training_features[y[train] == label]
        mean = values.mean(axis=0)
        within += ((values - mean) ** 2).sum(axis=0)
        between += len(values) * (mean - overall) ** 2
    scores = np.divide(
        between / (len(classes) - 1), within / n_residual,
        where=within > 0, out=np.full(len(retained), np.inf),
    )
    selected = np.argsort(-scores, kind="stable")[:k]
    return {
        "selected_indices": np.sort(retained[selected]).tolist(),
        "scores": [float(score) if np.isfinite(score) else None for score in scores],
        "perfect_separation_indices": retained[within == 0].tolist(),
        "scored_indices": retained.tolist(), "train_groups": np.unique(groups[train]).tolist(),
        "method": "anova_f", "k": k,
    }


def fit_glm(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    import statsmodels.api as sm

    if p.get("X") is None:
        raise ValueError(f"{op} requires X")
    X = np.asarray(p["X"], dtype=float)
    y = finite_vector(p.get("y", raw), name="GLM response")
    if X.ndim != 2 or not X.shape[1] or X.shape[0] != len(y) or not np.isfinite(X).all():
        raise ValueError(f"{op} requires an aligned, finite X matrix.")
    validate_model_parameters(op, p)
    site_levels = None
    drift_order = None
    if op == "site_covariate_glm" and p.get("site_as_covariate", True):
        from fnirs_flow.execution.scientific_ml import checked_groups

        site = checked_groups(p.get("site"), len(y))
        site_levels = np.unique(site)
        if site_levels.size < 2:
            raise ValueError("A site-covariate GLM requires two or more sites.")
        reference = p.get("reference_site", "auto")
        if reference != "auto":
            matches = np.flatnonzero(site_levels.astype(str) == str(reference))
            if len(matches) != 1:
                raise ValueError("reference_site must identify an observed site")
            site_levels = np.r_[site_levels[matches], np.delete(site_levels, matches)]
        coding = p.get("coding", "dummy")
        # Rows are site levels, with the chosen reference first. Helmert
        # contrasts compare each new level to all preceding levels.
        contrasts = np.eye(len(site_levels))[:, 1:]
        if coding == "effect":
            contrasts[0, :] = -1
        elif coding == "helmert":
            for j in range(1, len(site_levels)):
                contrasts[:j, j - 1] = -1
                contrasts[j, j - 1] = j
        indices = np.argmax(site[:, None] == site_levels[None, :], axis=1)
        X = np.column_stack([X, contrasts[indices]])
    elif op == "glm_with_drift":
        drift_order = positive_count(p.get("drift_order"), name="drift_order")
        if X.shape[1] + drift_order + 1 >= len(y):
            raise ValueError("Drift order leaves no residual degrees of freedom.")
        drift = np.polynomial.legendre.legvander(np.linspace(-1, 1, len(y)), drift_order)[:, 1:]
        X = np.column_stack([X, drift])
    X = sm.add_constant(X)
    if len(y) <= X.shape[1] or np.linalg.matrix_rank(X) != X.shape[1]:
        raise ValueError(f"{op} requires an identifiable design and residual degrees of freedom.")
    if op == "logistic_regression":
        if not np.array_equal(np.unique(y), [0, 1]):
            raise ValueError("Logistic regression requires binary outcomes coded 0 and 1.")
        model = sm.Logit(y, X).fit(disp=False)
    elif op == "linear_mixed_effects_glm":
        from fnirs_flow.execution.scientific_ml import checked_groups

        groups = checked_groups(p.get("groups"), len(y))
        if np.unique(groups).size < 3 or np.unique(groups).size == len(y):
            raise ValueError("A random intercept requires replicated observations and at least three groups.")
        random_columns = []
        if p.get("random_intercept", True):
            random_columns.append(np.ones(len(y)))
        if p.get("random_slope", False):
            varying = np.flatnonzero(np.any(X != X[0], axis=0))
            if len(varying) != 1:
                raise ValueError("random_slope requires exactly one varying predictor")
            random_columns.append(X[:, varying[0]])
        random_design = np.column_stack(random_columns)
        model = sm.MixedLM(y, X, groups=groups, exog_re=random_design).fit(reml=p.get("reml", True))
        if not model.converged:
            raise ValueError("The specified mixed model did not converge.")
    else:
        model = sm.OLS(y, X).fit()
    residuals = getattr(model, "resid", y - model.predict(X))
    result = {
        "params": model.params.tolist(),
        "pvalues": model.pvalues.tolist(),
        "residuals": np.asarray(residuals).tolist(),
    }
    if site_levels is not None:
        result.update(
            site_reference=site_levels[0].item(), site_indicator_levels=site_levels[1:].tolist(),
            coding=coding, site_contrasts=contrasts.tolist(),
        )
    if op == "site_covariate_glm":
        result["site_as_covariate"] = site_levels is not None
    if op == "linear_mixed_effects_glm":
        result.update(
            reml=bool(model.reml), random_intercept=p.get("random_intercept", True),
            random_slope=p.get("random_slope", False), covariance_structure="unstructured",
            random_effects_covariance=np.asarray(model.cov_re).tolist(),
        )
    if drift_order is not None:
        result["drift_order"] = drift_order
    return result


def site_diagnostics(call: ScientificInputs) -> Any:
    op = call.operation_id
    raw = call.observations
    p = call.parameters
    from fnirs_flow.execution.scientific_ml import checked_groups

    data = _array(raw)
    batch_value = p.get("batch")
    if batch_value is None:
        batch_value = p.get("site")
    batch = np.asarray(batch_value) if batch_value is not None else np.asarray([])
    if op == "site_metadata_extraction":
        batch = checked_groups(batch, batch.size)
        if not batch.size:
            raise ValueError("Supply at least one site identifier.")
        return {
            "sites": np.unique(batch).tolist(),
            "counts": {str(v): int((batch == v).sum()) for v in np.unique(batch)},
        }
    if batch.size == 0:
        raise ValueError(f"{op} requires batch/site labels")
    if data.ndim == 1:
        data = data[None, :]
    if batch.ndim != 1 or batch.size != data.shape[-1]:
        raise ValueError(f"{op} requires one batch/site label per observation ({data.shape[-1]} expected)")
    batch = checked_groups(batch, data.shape[-1])
    if not np.isfinite(data).all():
        raise ValueError("Site analysis requires finite observations.")
    return {
        str(v): {
            "n": int((batch == v).sum()),
            "mean": np.apply_along_axis(finite_mean, -1, data[..., batch == v]).tolist(),
        }
        for v in np.unique(batch)
    }


def augment_series(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    data = _array(raw)
    noise = float(p.get("noise_std", 0.01))
    if not data.size or not np.isfinite(data).all() or not 0 <= noise < np.inf:
        raise ValueError("Provide finite input and a nonnegative noise_std for Gaussian augmentation.")
    rng = np.random.default_rng(random_seed(p.get("random_state", 0)))
    return data + rng.normal(0, noise * np.std(data), data.shape)


def interpret_model(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from sklearn.inspection import permutation_importance
    from sklearn.svm import SVC

    from fnirs_flow.execution.scientific_ml import checked_groups, classification_data

    x, y = classification_data(raw, p)
    test_x, test_y = classification_data(p.get("X_test"), {"y": p.get("y_test")})
    train_groups = checked_groups(p.get("groups"), len(y))
    test_groups = checked_groups(p.get("test_groups"), len(test_y))
    if np.intersect1d(train_groups, test_groups).size or x.shape[1] != test_x.shape[1]:
        raise ValueError("Interpretability requires a compatible, subject-disjoint holdout.")
    if not np.isin(test_y, np.unique(y)).all():
        raise ValueError("The holdout contains classes without training examples.")
    seed = random_seed(p.get("random_state", 0))
    repeats = positive_count(p.get("n_repeats", 5), name="n_repeats")
    model = SVC().fit(x, y)
    importance = permutation_importance(model, test_x, test_y, random_state=seed, n_repeats=repeats)
    return {
        "feature_importance_mean": importance.importances_mean.tolist(),
        "feature_importance_std": importance.importances_std.tolist(),
        "evaluation": "subject_disjoint_holdout", "n_repeats": repeats, "random_state": seed,
    }


def optimize_model(call: ScientificInputs) -> Any:
    raw = call.observations
    p = call.parameters
    from sklearn.svm import SVC

    from fnirs_flow.execution.scientific_ml import evaluate_classifier

    return evaluate_classifier(SVC(), raw, p, nested=True, require_groups=True)
