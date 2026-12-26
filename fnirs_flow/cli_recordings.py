"""Opt-in local recording conversion, exploratory timing and repeated-measures fits."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any


def register_commands(subparsers) -> None:
    convert = subparsers.add_parser("prepare-nirs", help="Stage MATLAB .nirs as SNIRF with audited event tables")
    convert.add_argument("--position-unit", choices=["m", "cm", "mm"], help="Override the input coordinate unit")
    convert.add_argument("--duration", metavar="LABEL=SECONDS", action="append", default=[],
                         help="Supply a duration only when no verified duration exists (repeatable)")
    convert.add_argument("--split-marker", metavar="LABEL", action="append", default=[],
                         help="Suffix occurrences of a marker with their ordinal (repeatable)")
    infer = subparsers.add_parser("infer-stimuli", help="Rank exploratory Hb response onsets without using markers")
    infer.add_argument("--durations", type=float, nargs="+", default=[0.0], help="Template durations in s, 0 = impulse")
    infer.add_argument("--hrf-model", choices=["spm", "glover"], default="glover")
    infer.add_argument("--polarity", choices=["positive", "negative", "either"], default="positive")
    infer.add_argument("--min-score", type=float, default=0.5, help="Minimum template correlation per pair")
    infer.add_argument("--score-mode", choices=("paired", "cbsi"), default="paired",
                       help="Threshold each chromophore or a direction-checked CBSI contrast")
    infer.add_argument("--min-projection-sd", type=float, default=1.5,
                       help="CBSI only. Minimum relative projection amplitude in SD units, 0 disables the gate")
    infer.add_argument("--short-regression", choices=("off", "nearest"), default="off",
                       help="Regress a nearby short pair before searching the long channels")
    infer.add_argument("--max-short-distance-mm", type=float, default=25.0,
                       help="Maximum midpoint distance for nearest short-channel regression in mm")
    infer.add_argument("--support-mode", choices=("auto", "global", "local"), default="auto")
    infer.add_argument("--neighborhood-size", type=int, default=5)
    infer.add_argument("--min-fraction", type=float, default=0.5, help="Required fraction of supporting pairs")
    infer.add_argument("--min-separation-s", type=float, default=10.0)
    infer.add_argument("--baseline-s", type=float, default=8.0)
    infer.add_argument("--pair", action="append", help="Use only these source-detector pairs (repeatable)")
    infer.add_argument("--bandpass", type=float, nargs=2, metavar=("LOW_HZ", "HIGH_HZ"),
                       help="Optional zero-phase FIR on optical density or already converted Hb")
    infer.add_argument("--ppf", type=float, default=6.0)
    infer.add_argument("--sci-threshold", type=float, help="Use SCI to select pairs from intensity or OD")
    infer.add_argument("--tddr", action=argparse.BooleanOptionalAction, default=True)
    for command in (convert, infer):
        command.add_argument("source", type=Path, help="Single recording or folder of recordings")
        command.add_argument("--outdir", type=Path, required=True, help="New destination outside the source tree")
        command.set_defaults(func=_batch)
    mixed = subparsers.add_parser("fit-mixed", help="Fit random intercepts for one long-format outcome")
    mixed.add_argument("table", type=Path, help="CSV/TSV containing one observation per row")
    mixed.add_argument("--outcome", required=True)
    mixed.add_argument("--group", required=True, help="Top-level grouping column")
    mixed.add_argument("--nested", help="Optional grouping column nested within --group")
    mixed.add_argument("--factor", action="append", default=[])
    mixed.add_argument("--covariate", action="append", default=[])
    mixed.add_argument("--interaction", action="append", default=[], help="Declared predictors joined by ':'")
    mixed.add_argument("--reml", action=argparse.BooleanOptionalAction, default=True)
    mixed.add_argument("--output", type=Path, required=True)
    mixed.set_defaults(func=_fit)


def _fit(args: argparse.Namespace) -> int:
    try:
        import numpy as np
        import pandas as pd

        from fnirs_flow.analysis.mixed_model import fit_mixed_model

        table = pd.read_csv(args.table, sep="\t" if args.table.suffix.lower() == ".tsv" else ",",
                            dtype=str, keep_default_na=False, encoding="utf-8-sig")
        try:
            result = fit_mixed_model(table, outcome=args.outcome, group=args.group, nested=args.nested,
                                     factors=args.factor, covariates=args.covariate,
                                     interactions=args.interaction, reml=args.reml)
        except np.linalg.LinAlgError as exc:
            raise ValueError(f"Singular mixed model: {exc}") from exc
        _json(args.output, result)
    except (ValueError, ImportError, OSError, RuntimeError) as exc:
        print(f"Error: {exc}")
        return 1
    return 0


def _json(path: Path, value: Any) -> None:
    encoded = json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)
    with path.open("x", encoding="utf-8") as output:
        output.write(encoded + "\n")


def _records(source: Path, convert: bool) -> list[Path]:
    from fnirs_flow.data.native import has_nirx_wavelengths, nirx_stem
    from fnirs_flow.infrastructure.filesystem import is_visible_data_file

    if source.is_file():
        if source.suffix.lower() not in (".hdr", ".snirf", ".nirs"):
            raise ValueError("Expected a .nirs, .hdr or .snirf recording")
        if convert and source.suffix.lower() != ".nirs":
            raise ValueError("prepare-nirs requires MATLAB .nirs input")
        return [source]
    if not source.is_dir():
        raise ValueError("Input path not found")
    items = sorted(p for p in source.rglob("*") if is_visible_data_file(p, root=source)
                   and p.resolve().is_relative_to(source))
    native = {p.with_suffix("") for p in items if p.suffix.lower() == ".nirs"}
    return [p for p in items if p.suffix.lower() == ".nirs" or (not convert and (
        p.suffix.lower() == ".snirf" or (p.suffix.lower() == ".hdr" and has_nirx_wavelengths(p)
        and p.with_name(nirx_stem(p)) not in native)))]


def _convert(args, source: Path, out: Path, key: str) -> dict:
    from fnirs_flow.acquisition.exports import write_snirf
    from fnirs_flow.acquisition.matlab_nirs import read_matlab_nirs
    from fnirs_flow.acquisition.signals import file_hash
    from fnirs_flow.data.native import native_files

    def sidecar_hashes() -> dict[str, str]:
        return {p.relative_to(source.parent).as_posix(): file_hash(p) for p in native_files(source) if p != source}

    sidecars = sidecar_hashes()
    source_hash = file_hash(source)
    signal, geometry = read_matlab_nirs(source, position_unit=args.position_unit)
    if (
        sidecars != sidecar_hashes() or source_hash != signal.metadata["source_sha256"]
        or source_hash != file_hash(source)
    ):
        raise ValueError("NIRS_SOURCE_CHANGED: recording or companions changed during conversion")
    settings = {}
    for definition in args.duration:
        label, _, seconds = definition.partition("=")
        duration = float(seconds)
        if not label or label in settings or not math.isfinite(duration) or duration <= 0:
            raise ValueError("Provide unique LABEL=SECONDS with positive finite seconds")
        settings[label] = duration
    counts: Counter[str] = Counter()
    events = signal.metadata["events"]
    for event in events:
        label = event["trial_type"]
        counts[label] += 1
        if label in settings and event["duration_basis"] == "point_only":
            event.update(duration=settings[label], duration_basis="user_supplied")
        if label in args.split_marker:
            event["trial_type"] = f"{label}_{counts[label]}"
    # A technical recording key is not an inferred participant identifier.
    prefix = f"task-recording_run-{key}"
    write_snirf(signal, out / f"{prefix}_nirs.snirf", geometry=geometry)
    if events:
        with (out / f"{prefix}_events.tsv").open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, list(events[0]), delimiter="\t", lineterminator="\n")
            writer.writeheader()
            for event in events:
                writer.writerow({**event, "onset": format(event["onset"], ".15g")})
    return {"events": len(events), "counts": dict(counts), "review": signal.metadata["review"],
            "unused_labels": sorted((set(settings) | set(args.split_marker)) - set(counts)),
            "time_origin_s": signal.metadata["time_origin_s"], "pairs": len(signal.channels),
            "source_sha256": source_hash, "sidecar_sha256": sidecars,
            "parameters": {"position_unit": signal.metadata["position_unit"],
                           "position_unit_override": args.position_unit,
                           "duration_defaults_s": settings, "split_markers": sorted(set(args.split_marker))},
            "output_sha256": {p.name: file_hash(p) for p in sorted(out.glob(f"{prefix}_*")) if p.is_file()}}


def _infer(args, source: Path, out: Path, key: str) -> dict:
    from fnirs_flow.adapters.hb_stimulus import infer_recording
    from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf

    params = {name: getattr(args, name) for name in (
        "durations", "hrf_model", "polarity", "min_score", "min_fraction", "min_separation_s",
        "baseline_s", "ppf", "tddr", "sci_threshold", "support_mode", "neighborhood_size",
        "score_mode", "min_projection_sd", "short_regression", "max_short_distance_mm", "bandpass")}
    raw = read_raw_snirf(source, preload=True, verbose="ERROR")
    result = infer_recording(raw, pairs=args.pair, **params)
    result["parameters"] = params
    result["interpretation"] += " Scores are not probabilities."
    _json(out / f"run-{key}_hb_candidates.json", result)
    return {"candidate_count": len(result["candidates"]), "pairs_used": len(result["pairs_used"])}


def _batch(args: argparse.Namespace) -> int:
    source = args.source.resolve()
    out = args.outdir.resolve()
    convert = args.command == "prepare-nirs"
    try:
        if out.exists() or (source.is_dir() and out.is_relative_to(source)):
            raise ValueError("Choose a new output directory outside the input tree")
        files = _records(source, convert)
        if not files:
            raise ValueError("No supported recordings found")
        out.mkdir(parents=True)
        records = []
        failed = 0
        for file in files:
            relative = file.relative_to(source if source.is_dir() else source.parent).as_posix()
            key = hashlib.sha256(relative.encode()).hexdigest()[:16]
            row = {"source": relative, "key": key}
            try:
                with TemporaryDirectory(dir=out) as tmp:
                    details = (_convert if convert else _infer)(args, file, Path(tmp), key)
                    Path(tmp).rename(out / key)
                row.update(status="ok", **details)
            except (ValueError, OSError, RuntimeError, ImportError, OverflowError) as exc:
                row.update(status="error", error=str(exc))
                failed += 1
            records.append(row)
        _json(out / "recordings.json", records)
        print(f"{len(files) - failed} succeeded, {failed} failed. Review {out / 'recordings.json'}")
        return int(bool(failed))
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(f"Error: {exc}")
        return 1
