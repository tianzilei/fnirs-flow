"""Read local coordinate references and form sparse, explicitly keyed annotations."""

from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import sparse

XYZ = ["x", "y", "z"]
SPACE = "mni152_2mm"
KEYS = ["id", "study_id", "contrast_id"]


@dataclass(frozen=True)
class StudysetRef:
    digest: str
    analyses: pd.DataFrame
    points: pd.DataFrame


@dataclass(frozen=True)
class Texts:
    digest: str
    table: pd.DataFrame


@dataclass(frozen=True)
class Features:
    digest: str
    ids: list[str]
    terms: list[str]
    values: sparse.csr_matrix
    audit: dict[str, Any]


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def file_hash(path):
    checksum = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def positive(value, name, *, integer=False):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not np.isfinite(value) or value <= 0:
        raise ValueError(f"Provide a finite positive {name}.")
    if integer and int(value) != value:
        raise ValueError(f"Provide an integer {name}.")
    return int(value) if integer else float(value)


def _unique(frame, key):
    if (
        key not in frame
        or frame[key].isna().any()
        or frame[key].duplicated().any()
        or not all(isinstance(k, str) and k.strip() for k in frame[key])
    ):
        raise ValueError(f"Expected unique nonempty string keys in {key}.")


def _parquet(root, group):
    """Read only the projected columns. Full releases include large nested metadata and images."""
    import pyarrow.parquet as pq

    def read(name, required, optional=()):
        file = pq.ParquetFile(root / (name + ".parquet"))
        columns = [*required, *(k for k in optional if k in file.schema_arrow.names)]
        return file.read(columns=columns).to_pandas()

    studies = read("studies", ["study_id", "name"], ["description"]).rename(columns={"name": "title"})
    _unique(studies, "study_id")
    a = read("analyses", KEYS)
    if not a.study_id.isin(studies.study_id).all():
        raise ValueError("Unknown parent study in analyses.")
    a = a.merge(studies, on="study_id", validate="many_to_one")
    if (root / "texts.parquet").exists():
        t = read("texts", ["id"], ["abstract"])
        if "abstract" in t:
            a = a.merge(t, how="left", on="id", validate="one_to_one")
    c = read("coordinates", [*KEYS, *XYZ, "space"])
    native = None
    if group:
        file = pq.ParquetFile(root / "annotations.parquet")
        terms = [k for k in file.schema_arrow.names if k.startswith(group)]
        native = file.read(columns=["id", *terms]).to_pandas()
    return a, c, native


def _nimads(path, group):
    from nimare.studyset import Studyset

    s = Studyset.from_nimads(str(path), target=None)
    meta = s.metadata
    a = meta[KEYS].copy()
    if "study_name" in meta:
        a["title"] = meta["study_name"]
    for col in ["abstract", "description"]:
        if col in s.texts:
            a[col] = a.id.map(s.texts.set_index("id")[col])
    return a, s.coordinates.copy(), s.annotations_df if group else None


def _features(digest, ids, terms, values, settings):
    matrix = sparse.csr_matrix(values)
    matrix.eliminate_zeros()
    if not terms or not np.isfinite(matrix.data).all() or (matrix.data < 0).any():
        raise ValueError("Expected finite non-negative term weights and a nonempty vocabulary.")
    audit = dict(
        settings,
        reference_sha256=digest,
        rows=len(ids),
        terms=len(terms),
        vocabulary_sha256=fingerprint(terms),
        row_ids_sha256=fingerprint(ids),
        zero_rows=[ids[i] for i in np.flatnonzero(np.diff(matrix.indptr) == 0)],
    )
    return Features(digest, ids, terms, matrix, audit)


def read_studyset(path: Path, release, space_policy="exclude", study_policy="unique_only", feature_group=""):
    from nimare.utils import tal2mni

    if not isinstance(release, str) or not release.strip():
        raise ValueError("Identify the reference release.")
    if space_policy not in {"error", "exclude"} or study_policy not in {"unique_only", "first_by_id"}:
        raise ValueError("Unknown space or study selection policy.")
    group = feature_group.rstrip("_") + "__" if feature_group else ""
    if path.is_dir():
        files = [path / (name + ".parquet") for name in ("analyses", "studies", "coordinates")]
        if group:
            files.append(path / "annotations.parquet")
        files += [path / name for name in ("texts.parquet", "studyset.json") if (path / name).exists()]
        loader = _parquet
    elif path.suffix.lower() == ".json":
        files, loader = [path], _nimads
    else:
        raise ValueError("Provide NIMADS JSON or a NeuroStore Parquet directory.")
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError("Missing or linked reference table.")
    hashes = {p.name: file_hash(p) for p in files}
    a, c, native = loader(path, group)
    _unique(a, "id")
    if a.duplicated(KEYS[1:]).any() or any(
        a[k].isna().any() or a[k].astype(str).str.strip().eq("").any() for k in KEYS[1:]
    ):
        raise ValueError("Missing or repeated study/analysis key.")
    if c.empty or not c.id.isin(a.id).all():
        raise ValueError("No coordinates or unknown analysis IDs.")
    indexed = a.set_index("id")
    for key in KEYS[1:]:
        if not c[key].eq(c.id.map(indexed[key])).all():
            raise ValueError(f"Coordinate {key} disagrees with the full analysis key.")
    # Never inspect only the converted space column. Unknown native spaces can be relabelled.
    spaces = c.space.fillna("UNKNOWN")
    invalid = ~spaces.isin(["MNI", SPACE, "TAL", "Talairach"]) | ~np.isfinite(c[XYZ].to_numpy(float)).all(axis=1)
    if invalid.any() and space_policy == "error":
        raise ValueError("Unsupported native space or invalid coordinates in reference.")
    reason = pd.Series("", index=a.index)
    reason.loc[~a.id.isin(c.id)] = "no_coordinates"
    reason.loc[a.id.isin(c.loc[invalid, "id"])] = "invalid_coordinates_or_space"
    eligible = a[reason.eq("")].sort_values("id")
    dup = eligible.study_id.duplicated(keep=False if study_policy == "unique_only" else "first")
    reason.loc[eligible.index[dup]] = "multiple_analyses"
    accepted = eligible.loc[~dup].copy()
    if accepted.empty:
        raise ValueError("No eligible studies after space and independence checks.")
    exclusions = a.loc[reason.ne(""), KEYS].copy()
    exclusions["reason"] = reason.loc[exclusions.index]
    points = c.loc[c.id.isin(accepted.id), ["id", "space", *XYZ]].copy()
    points[XYZ] = points[XYZ].astype(float)
    tal = points.space.isin(["TAL", "Talairach"])
    if tal.any():
        points.loc[tal, XYZ] = tal2mni(points.loc[tal, XYZ].to_numpy())
    points = points.rename(columns={"space": "native_space"})
    audit = dict(
        release=release,
        files=hashes,
        nimare=version("nimare"),
        target=SPACE,
        native_spaces={str(k): int(v) for k, v in spaces.value_counts().items()},
        input_studies=a.study_id.nunique(),
        input_analyses=len(a),
        input_points=len(c),
        invalid_points=int(invalid.sum()),
        eligible_points=len(points),
        eligible_analyses=len(accepted),
        tal2mni_points=int(tal.sum()),
        space_policy=space_policy,
        study_policy=study_policy,
        exclusions={k: int(v) for k, v in exclusions.reason.value_counts().items()},
    )
    digest = fingerprint(audit)
    audit["reference_sha256"] = digest
    result = {
        "studyset": StudysetRef(digest, accepted[KEYS], points),
        "texts": Texts(digest, accepted.drop(columns=KEYS[1:])),
        "audit": audit,
    }
    if group:
        _unique(native, "id")
        features = [k for k in native if k.startswith(group)]
        use = native.set_index("id").reindex(accepted.id)
        result["features"] = _features(
            digest,
            accepted.id.tolist(),
            features,
            use[features].to_numpy(float),
            {"feature_group": group, "weighting": "native"},
        )
    return result, exclusions


def annotate(texts: Texts, column, weighting, min_df, max_df):
    from nimare.utils import get_resource_path
    from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer

    df = texts.table
    _unique(df, "id")
    if column not in df or column in KEYS:
        raise ValueError(f"No text field {column!r} in this corpus. Available fields: {list(df.columns)}.")
    if weighting not in {"count", "tfidf"}:
        raise ValueError("Choose count or tfidf weighting.")
    minimum = positive(min_df, "min_df", integer=True)
    maximum = positive(max_df, "max_df")
    documents = df[column].fillna("").str.strip()
    keep = documents.ne("")
    if maximum > 1 or keep.sum() * maximum < minimum:
        raise ValueError("Check min_df and max_df against the available nonempty documents.")
    # Match NiMARE generate_counts, retaining CSR instead of densifying the corpus.
    stop = Path(get_resource_path()) / "neurosynth_stoplist.txt"
    vectorizer = TfidfVectorizer if weighting == "tfidf" else CountVectorizer
    v = vectorizer(min_df=minimum, max_df=maximum, stop_words=stop.read_text().splitlines(), ngram_range=(1, 2))
    matrix = v.fit_transform(documents[keep])
    settings = dict(
        weighting=weighting,
        text_column=column,
        min_df=minimum,
        max_df=maximum,
        missing_text=df.loc[~keep, "id"].tolist(),
        stoplist_sha256=file_hash(stop),
        sklearn=version("scikit-learn"),
        nimare=version("nimare"),
    )
    return _features(texts.digest, df.loc[keep, "id"].tolist(), v.get_feature_names_out().tolist(), matrix, settings)
