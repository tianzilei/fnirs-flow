"""Run-local NiMARE operations. Only summaries, tables and sparse files reach the artifact store."""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

from fnirs_flow.execution.acquisition_handlers import _emit


def _path(params, key):
    value = params.get(key)
    if not value or not isinstance(value, str):
        raise ValueError(f"Set {key} to a project file or folder.")
    root = Path(params.get("_base_dir") or Path.cwd()).resolve(strict=True)
    p = (root / value).resolve()
    if not p.is_relative_to(root) or not p.exists():
        raise ValueError(f"{key} must exist inside the project.")
    return p


def _in(params, key):
    value = params.get("_inputs", {}).get(key)
    if value is None:
        raise ValueError(f"Required input port: {key}.")
    return value


def _output(params):
    if not params.get("_outdir"):
        return None
    folder = Path(params["_outdir"])
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _local_dir(folder, params):
    local = Path(params.get("_local_dir", folder))
    local.mkdir(parents=True, exist_ok=True)
    return local


def _write_exclusions(folder, exclusions, params, audit):
    from fnirs_flow.analysis.meta_reference import file_hash

    table = folder / "excluded.tsv"
    exclusions.to_csv(table, sep="\t", index=False)
    # Web projects retain both the current derivatives and the original attempt
    # in a 10 MiB bundle. Keep large row-level audits local like the matrix.
    if table.stat().st_size <= 1024**2:
        return table
    local = _local_dir(folder, params) / "excluded.tsv.gz"
    with table.open("rb") as source, local.open("wb") as dest:
        with gzip.GzipFile(filename="", mode="wb", fileobj=dest, mtime=0) as stream:
            shutil.copyfileobj(source, stream)
    audit["local_exclusions"] = {"file": local.name, "rows": len(exclusions), "tsv_sha256": file_hash(table)}
    table.unlink()
    return local


def _write_features(folder, features, params):
    from scipy.sparse import save_npz

    data = _local_dir(folder, params) / "terms.npz"
    axes = folder / "axes.json"
    save_npz(data, features.values)
    axes.write_text(json.dumps({"ids": features.ids, "terms": features.terms}, ensure_ascii=False), encoding="utf-8")
    return [data, axes]


def studyset_import(context):
    from fnirs_flow.analysis.meta_reference import read_studyset

    p = context.parameters
    data, exclusions = read_studyset(
        _path(p, "studyset_path"),
        p.get("release"),
        p.get("space_policy", "exclude"),
        p.get("study_policy", "unique_only"),
        p.get("feature_group", ""),
    )
    files = []
    if folder := _output(p):
        excluded = _write_exclusions(folder, exclusions, p, data["audit"])
        accepted = folder / "eligible.tsv"
        data["studyset"].analyses.to_csv(accepted, sep="\t", index=False)
        files.extend([excluded, accepted])
        if "features" in data:
            files.extend(_write_features(folder, data["features"], p))
            data["audit"]["annotations"] = data["features"].audit
    _emit(context, "studyset_import", {"audit": data["audit"]}, files)
    return data


def text_term_annotation(context):
    import pandas as pd

    from fnirs_flow.analysis.meta_reference import Texts, annotate, file_hash

    p = context.parameters
    texts = p.get("_inputs", {}).get("texts")
    if p.get("text_path"):
        if texts is not None:
            raise ValueError("Choose either text_path or the texts input.")
        path = _path(p, "text_path")
        if path.suffix.lower() not in {".csv", ".tsv"}:
            raise ValueError("Specify a CSV or TSV text table.")
        df = pd.read_csv(
            path,
            sep="\t" if path.suffix.lower() == ".tsv" else ",",
            encoding="utf-8-sig",
            dtype=str,
            keep_default_na=False,
        )
        if "id" not in df:
            df = df.rename(columns={"source_id": "id"})
        texts = Texts(file_hash(path), df)
    if texts is None:
        raise ValueError("Connect a texts input or configure text_path.")
    values = annotate(
        texts, p.get("text_column", "abstract"), p.get("weighting", "tfidf"), p.get("min_df"), p.get("max_df")
    )
    files = _write_features(folder, values, p) if (folder := _output(p)) else []
    _emit(context, "text_term_annotation", {"audit": values.audit}, files)
    return {"features": values, "audit": values.audit}


def roi_analysis_selection(context):
    from fnirs_flow.analysis.meta_roi import select

    p = context.parameters
    ref = _in(p, "studyset")
    selection = select(
        ref, p, p.get("_inputs", {}).get("registration"), _path(p, "mask_path") if p.get("mask_path") else None
    )
    data = {"selection": selection}
    if selection["roi"].get("approximate_mni"):
        data["warnings"] = ["NFRI channel projection is an approximate MNI location. Check registration uncertainty."]
    files = []
    if folder := _output(p):
        table = folder / "roi_hit_studies.tsv"
        counts = {}
        for point in selection["hit_points"]:
            counts[point["id"]] = counts.get(point["id"], 0) + 1
        studies = ref.analyses[ref.analyses.id.isin(selection["selected"])].copy()
        studies["hit_peaks"] = studies.id.map(counts)
        studies.to_csv(table, sep="\t", index=False)
        files.append(table)
    return _emit(context, "roi_analysis_selection", data, files)


def roi_term_decoding(context):
    import pandas as pd

    from fnirs_flow.analysis.meta_roi import decode

    p = context.parameters
    data = decode(_in(p, "studyset"), _in(p, "selection"), _in(p, "features"), p)
    if data["audit"]["sparse_or_constant"]:
        data["warnings"] = ["Sparse or constant terms have descriptive frequencies only."]
    files = []
    if folder := _output(p):
        table = folder / "roi_terms.tsv"
        pd.DataFrame(data["results"]).to_csv(table, sep="\t", index=False)
        files.append(table)
    return _emit(context, "roi_term_decoding", data, files)


def method_settings(result):
    """Small provenance fields only. Never copy texts, locations of files or ID sets to reports."""
    audit = result.get("audit", {})
    selection = result.get("selection", {})
    roi = selection.get("roi", {})
    settings = {
        k: audit[k]
        for k in (
            "reference_sha256",
            "nimare",
            "sklearn",
            "input_studies",
            "eligible_analyses",
            "invalid_points",
            "tal2mni_points",
            "rows",
            "terms",
            "vocabulary_sha256",
            "weighting",
            "selected_n",
            "background_n",
            "tested_terms",
            "sparse_or_constant",
            "family",
            "interpretation",
            "forward_test_suppressed",
        )
        if k in audit
    }
    if selection:
        settings.update(roi_hits=len(selection["selected"]), background=len(selection["background"]))
        settings.update(
            {k: roi[k] for k in ("centre_mm", "cortex_sd_mm", "mask_sha256", "approximate_mni") if k in roi}
        )
    return settings
