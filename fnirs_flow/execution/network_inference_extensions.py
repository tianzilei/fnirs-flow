"""Reference FC maps and exploratory directed graphs on independent observations."""

from __future__ import annotations

from math import comb

import numpy as np
from scipy.stats import kurtosis, shapiro, skew

from fnirs_flow.execution.scientific_connectivity import fisher_z, scaled_signals
from fnirs_flow.execution.scientific_inputs import ScientificInputs


def distinct_labels(value, n):
    if (
        not isinstance(value, (tuple, list))
        or len(value) != n
        or not all(isinstance(x, str) and x.strip() for x in value)
        or len({x.strip() for x in value}) != n
    ):
        raise ValueError("Provide distinct nonempty identifiers in observation order.")
    return [x.strip() for x in value]


def _maps(matrix, names, subject):
    """Bergonzi et al., §2. Self-pairs are excluded before Fisher transformation."""
    if isinstance(matrix, dict):
        if "subject_id" in matrix and distinct_labels([matrix["subject_id"]], 1)[0] != subject:
            raise ValueError("Matrix subject_id conflicts with the declared subject.")
        labels = distinct_labels(matrix.get("node_names"), len(names))
        if set(labels) != set(names):
            raise ValueError("Incompatible FC node order or missing nodes.")
        order = [labels.index(name) for name in names]
        matrix = np.asarray(matrix["connectivity_matrix"], dtype=float)
        if matrix.shape != (len(names), len(names)):
            raise ValueError("Each labelled FC must match its node_names.")
        matrix = matrix[np.ix_(order, order)]
    r = np.asarray(matrix, dtype=float)
    if (r.ndim != 2 or len(r) < 4 or len(r) != r.shape[1]
            or not np.allclose(r, r.T, rtol=1e-7, atol=1e-14) or not np.allclose(np.diag(r), 1, rtol=1e-7, atol=0)):
        raise ValueError("Provide a symmetric Pearson matrix with unit diagonal and at least four nodes.")
    return fisher_z(r[~np.eye(len(r), dtype=bool)].reshape(len(r), -1))


def _chromophore(matrices):
    kinds = {m["chromophore"] for m in matrices if isinstance(m, dict) and m.get("chromophore")}
    if len(kinds) > 1:
        raise ValueError("Incompatible FC chromophore labels.")
    return next(iter(kinds), None)


def reference_fc(call: ScientificInputs):
    cohort = call.observations
    if not isinstance(cohort, (np.ndarray, list, tuple)) or len(cohort) < 2:
        raise ValueError("Provide at least two independent reference matrices.")
    subjects = distinct_labels(call.parameters.get("reference_ids"), len(cohort))
    names = distinct_labels(
        call.parameters.get("node_names"),
        len(cohort[0]["connectivity_matrix"] if isinstance(cohort[0], dict) else cohort[0]),
    )
    average = np.zeros((len(names), len(names) - 1))
    for matrix, subject in zip(cohort, subjects, strict=True):
        z = _maps(matrix, names, subject)
        if z.shape != average.shape:
            raise ValueError("All reference matrices must share the node order and shape.")
        average += z / len(cohort)
    model = {"node_names": names, "reference_ids": subjects, "mean_z_off_diagonal": average}
    kind = _chromophore(cohort)
    if kind:
        model["chromophore"] = kind
    return model


def fc_similarity(call: ScientificInputs):
    p = call.parameters
    reference = call.inputs.get("reference", p.get("reference"))
    if not isinstance(reference, dict):
        raise ValueError("Connect a reference FC model.")
    nodes = reference["node_names"]
    names = distinct_labels(p.get("node_names", nodes if isinstance(call.observations, dict) else None), len(nodes))
    run_subject = call.context.parameters.get("_run_subject", p.get("subject_id"))
    subject = distinct_labels([run_subject], 1)[0]
    if "subject_id" in p and distinct_labels([p["subject_id"]], 1)[0] != subject:
        raise ValueError("Configured subject_id conflicts with the current run subject.")
    ids = distinct_labels(reference["reference_ids"], len(reference["reference_ids"]))
    if len(ids) < 2 or names != distinct_labels(nodes, len(nodes)) or subject in ids:
        raise ValueError("Check node order and exclude the target from the reference cohort.")
    _chromophore([reference, call.observations])
    z = _maps(call.observations, names, subject)
    ref = np.asarray(reference["mean_z_off_diagonal"], dtype=float)
    if z.shape != ref.shape or not np.isfinite(ref).all():
        raise ValueError("Incompatible reference FC maps.")
    if any(np.any(np.all(m == m[:, :1], axis=1)) for m in (z, ref)):
        raise ValueError("Spatial similarity is undefined for constant seed maps.")
    a, b = (scaled_signals(m) for m in (z, ref))
    for matrix in (a, b):
        matrix -= matrix[:, :1]
        matrix -= matrix.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1)
    values = np.clip(np.einsum("ij,ij->i", a, b) / norms, -1, 1)
    variable = np.ptp(values) > 1e-12
    return {
        "node_names": names,
        "subject_id": subject,
        "similarity": values,
        "mean": float(values.mean()),
        "std": float(values.std()),
        "skewness": float(skew(values)) if variable else None,
        "excess_kurtosis": float(kurtosis(values)) if variable else None,
    }


def _samples(call):
    p = call.parameters
    raw = call.observations
    if isinstance(raw, dict):
        x, names = raw["transformed"], raw["node_names"]
    else:
        x, names = raw, p.get("node_names")
    x = np.asarray(x, dtype=float)
    if p.get("independent_samples") is not True:
        raise ValueError("Confirm independent_samples. Raw autocorrelated fNIRS time points are not independent.")
    if (
        x.ndim != 2
        or x.shape[1] < 2
        or len(x) <= x.shape[1] + 1
        or not np.isfinite(x).all()
        or np.linalg.matrix_rank(x - x.mean(axis=0)) != x.shape[1]
    ):
        raise ValueError("Need finite, full rank samples by variables with residual degrees of freedom.")
    seed = p.get("random_state")
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ValueError("Specify an integer random_state between 0 and 2**32-1.")
    return x, distinct_labels(names, x.shape[1]), seed


def _direct(x, seed):
    try:
        from lingam import DirectLiNGAM
    except ImportError as exc:
        raise ImportError("Install fnirs-flow[causal] for DirectLiNGAM.") from exc

    model = DirectLiNGAM(random_state=seed).fit(x)
    return np.asarray(model.adjacency_matrix_), [int(i) for i in model.causal_order_]


def direct_lingam(call: ScientificInputs):
    x, names, seed = _samples(call)
    adjacency, order = _direct(x, seed)
    return {
        "node_names": names,
        "causal_order": order,
        "adjacency_target_by_source": adjacency,
        "preconditioned": isinstance(call.observations, dict),
        "interpretation": "exploratory linear DAG",
    }


def _linearize(parents, y):
    """MDL polynomial fit and first-order Taylor expansion at the median."""
    try:
        from sklearn.linear_model import LinearRegression
        from sklearn.preprocessing import PolynomialFeatures, StandardScaler
    except ImportError as exc:
        raise ImportError("Install fnirs-flow[causal] for CausalMorph.") from exc

    x = StandardScaler().fit_transform(parents)
    n, d = x.shape
    if comb(d + 4, 4) * n > 8_000_000:
        raise ValueError("Polynomial expansion is too large. Reduce the parent set.")
    best = np.inf
    for degree in range(1, 5):
        phi = PolynomialFeatures(degree=degree, include_bias=False)
        design = phi.fit_transform(x)
        fit = LinearRegression().fit(design, y)
        predicted = np.einsum("ij,j->i", design, fit.coef_) + fit.intercept_
        score = n * np.log(np.mean((y - predicted) ** 2) + 1e-10) + 2 * design.shape[1]
        if score < best:
            best = score
            center = np.median(x, axis=0)
            points = np.vstack([center, center + np.eye(d) * 0.01])
            values = np.einsum("ij,j->i", phi.transform(points), fit.coef_) + fit.intercept_
            approximation = values[0] + np.einsum("ij,j->i", x - center, (values[1:] - values[0]) / 0.01)
    return approximation


def causal_morph(call: ScientificInputs):
    """Reimplement the scalar residual path of CausalMorph at e0bf3b9.

    Local MT19937 matches the reference stream without changing global RNG.
    Reject invalid parent graphs rather than returning silently skipped columns.
    """
    x, names, seed = _samples(call)
    p = call.parameters
    prior = p.get("parent_graph")
    if (prior is None) != (p.get("causal_order") is None):
        raise ValueError("Supply both parent_graph and causal_order, or omit both to fit automatically.")
    if prior is None:
        graph, order = _direct(x, seed)
    else:
        graph = np.asarray(prior, dtype=float)
        order = p.get("causal_order")
    n, d = x.shape
    if (
        not isinstance(order, list)
        or not all(type(i) is int for i in order)
        or sorted(order) != list(range(d))
        or graph.shape != (d, d)
        or not np.isfinite(graph).all()
        or np.any(np.triu(graph[np.ix_(order, order)]))
    ):
        raise ValueError("Parent graph must be strictly lower triangular in causal_order (target by source).")
    rng = np.random.RandomState(seed)
    transformed = x.copy()
    changed = []
    for col in order:
        parents = x[:, graph[col] != 0]
        if not parents.shape[1]:
            continue
        if np.any(parents.var(axis=0) < 1e-8):
            raise ValueError("Very small parent variance. Standardize the observations first.")
        linear = _linearize(parents, x[:, col])
        residual = x[:, col] - linear
        if residual.std() < 1e-8:
            raise ValueError("Residual variance is too small for CausalMorph.")
        candidates = [
            rng.laplace(size=n),
            rng.uniform(-np.sqrt(3), np.sqrt(3), n),
            rng.exponential(size=n) - 1,
            rng.standard_t(3, size=n),
        ]
        noise = min((v - v.mean() for v in candidates), key=lambda v: shapiro(v).pvalue)
        rng.shuffle(noise)
        q, _ = np.linalg.qr(parents)
        noise -= np.einsum("ij,j->i", q, np.einsum("ij,i->j", q, noise))
        if noise.std() < 1e-8:
            raise ValueError("Orthogonalized synthetic residual is degenerate.")
        transformed[:, col] = linear + noise * (residual.std() / noise.std())
        changed.append(names[col])
    return {
        "transformed": transformed,
        "node_names": names,
        "synthetic_residual_nodes": changed,
        "initial_graph_target_by_source": graph,
        "causal_order": order,
        "random_state": seed,
    }
