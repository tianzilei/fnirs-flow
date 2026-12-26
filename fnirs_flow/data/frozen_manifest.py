"""Manifest-driven discovery for processed-Hb studies."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from fnirs_flow.data.processed_hb_models import DataManifest, ProcessedHbRun
from fnirs_flow.data.tabular import inclusion_flag, read_delimited_rows
from fnirs_flow.infrastructure.filesystem import sha256_file
from fnirs_flow.infrastructure.uri import ProjectURI, resolve_external_data_uri


def _resolve(uri_or_path: str, root: str | Path | None) -> Path:
    if uri_or_path.startswith("external-data://"):
        uri = ProjectURI(uri_or_path)
        bindings = {uri.authority: Path(root)} if root else {}
        local = resolve_external_data_uri(uri, bindings)
        if local is not None and local.is_file():
            return local
        raise FileNotFoundError(uri_or_path)
    p = Path(uri_or_path)
    if p.is_absolute() and p.is_file():
        return p
    if root:
        candidate = Path(root) / uri_or_path
        if candidate.is_file():
            return candidate
    elif p.is_file():
        return p
    raise FileNotFoundError(uri_or_path)


def _window_reference(
    row: dict[str, str], table: str | Path, runtime_root: str | Path | None
) -> tuple[str, str]:
    uri = row.get("window_set_uri") or row.get("window_set_path") or ""
    if not uri:
        return "", ""
    if uri.startswith("frozen_inputs/windows/"):
        return uri, (row.get("window_set_sha256") or "").strip()
    expected = (row.get("window_set_sha256") or "").strip()
    try:
        if uri.startswith("external-data://"):
            parsed = ProjectURI(uri)
            assert parsed.dataset_id is not None
            bindings = {parsed.dataset_id: Path(runtime_root)} if runtime_root else {}
            local = resolve_external_data_uri(parsed, bindings)
        else:
            candidates = [Path(table).parent / uri, Path(uri)]
            if runtime_root is not None:
                candidates.append(Path(runtime_root) / uri)
            local = next((path for path in candidates if path.is_file()), None)
        if local is not None and local.is_file():
            return str(local.resolve()), expected or sha256_file(local)
    except (OSError, ValueError):
        # The runner records unreadable/invalid window inputs at record scope.
        pass
    return uri, expected


def discover_frozen_processed_hb(
    signal_provenance_csv: str | Path,
    population_manifest_csv: str | Path,
    *,
    runtime_root: str | Path | None = None,
    events_uri: str = "",
    contrast_matrix_uri: str = "",
) -> DataManifest:
    """Join frozen tables by explicit ``fnirs_record_id`` (never filenames)."""
    signal_rows = read_delimited_rows(signal_provenance_csv, require_header=False)
    population_rows = read_delimited_rows(population_manifest_csv, require_header=False)

    def index(rows: list[dict[str, str]], name: str) -> dict[str, dict[str, str]]:
        result: dict[str, dict[str, str]] = {}
        for row in rows:
            key = row.get("fnirs_record_id", "").strip()
            if not key or key in result:
                raise ValueError(f"missing or duplicate fnirs_record_id in {name}: {key!r}")
            result[key] = row
        return result

    signals, populations = index(signal_rows, "signal provenance"), index(population_rows, "population manifest")
    runs: list[ProcessedHbRun] = []
    for record_id, pop in populations.items():
        signal = signals.get(record_id)
        window_uri, window_sha = _window_reference(pop, population_manifest_csv, runtime_root)
        if signal is None:
            runs.append(
                ProcessedHbRun(
                    linked_record_id=pop.get("linked_record_id", ""),
                    fnirs_record_id=record_id,
                    record_pair_id=pop.get("record_pair_id", record_id),
                    subject_id=pop.get("subject_id", ""),
                    session_id=pop.get("session_id", ""),
                    signal_uri=pop.get("fnirs_signal_uri", pop.get("fnirs_signal_path", "")),
                    window_set_uri=window_uri,
                    window_set_sha256=window_sha,
                    artifact_mask_uri=pop.get("artifact_mask_uri", ""),
                    artifact_mask_sha256=pop.get("artifact_mask_sha256", ""),
                    runtime_signal_path="",
                    analysis_included=False,
                    frozen_exclusion_reason="SIGNAL_PROVENANCE_MISSING",
                )
            )
            continue
        if not window_uri:
            window_uri, window_sha = _window_reference(signal, signal_provenance_csv, runtime_root)
        source = signal.get("fnirs_signal_path") or signal.get("fnirs_signal_uri", "")
        runtime = ""
        supplied = {token.strip().lower() for token in (
            signal.get("input_sha256", ""), signal.get("sha256", ""), pop.get("fnirs_signal_sha256", "")
        ) if token.strip()}
        if len(supplied) > 1:
            raise ValueError(f"Conflicting signal digests for {record_id}")
        sha = next(iter(supplied), "")
        try:
            local = _resolve(source, runtime_root)
            runtime = str(local)
            if not sha:
                sha = sha256_file(local)
        except FileNotFoundError:
            pass
        mask_uri = pop.get("artifact_mask_uri") or signal.get("artifact_mask_uri", "")
        mask_sha = (pop.get("artifact_mask_sha256") or signal.get("artifact_mask_sha256", "")).strip().lower()
        if mask_uri and not mask_sha and Path(mask_uri).is_absolute() and Path(mask_uri).is_file():
            mask_sha = sha256_file(Path(mask_uri))
        included = inclusion_flag(pop.get("analysis_included", pop.get("include", "true")))
        runs.append(
            ProcessedHbRun(
                linked_record_id=pop.get("linked_record_id", signal.get("linked_record_id", "")),
                fnirs_record_id=record_id,
                record_pair_id=pop.get("record_pair_id", signal.get("record_pair_id", record_id)),
                subject_id=pop.get("subject_id", signal.get("subject_id", "")),
                session_id=pop.get("session_id", signal.get("session_id", "")),
                signal_uri=source,
                window_set_uri=window_uri,
                window_set_sha256=window_sha,
                artifact_mask_uri=mask_uri,
                artifact_mask_sha256=mask_sha,
                runtime_signal_path=runtime,
                input_sha256=sha,
                declared_channel_count=(
                    int(signal["channel_count"]) if signal.get("channel_count", "").strip() else None
                ),
                sync_grade=pop.get("sync_grade", ""),
                event_primary_eligible=inclusion_flag(pop.get("event_primary_eligible", "")),
                lag_primary_eligible=inclusion_flag(pop.get("lag_primary_eligible", "")),
                observed_coverage=pop.get("observed_coverage"),
                analysis_included=included,
                frozen_exclusion_reason=pop.get("frozen_exclusion_reason") or None,
            )
        )

    return DataManifest(
        signal_provenance_uri=str(signal_provenance_csv),
        population_manifest_uri=str(population_manifest_csv),
        events_uri=events_uri,
        contrast_matrix_uri=contrast_matrix_uri,
        frozen_input_sha256={
            "signal_provenance": sha256_file(Path(signal_provenance_csv)),
            "population_manifest": sha256_file(Path(population_manifest_csv)),
            **({"events": sha256_file(Path(events_uri))} if events_uri else {}),
            **({"contrast_matrix": sha256_file(Path(contrast_matrix_uri))} if contrast_matrix_uri else {}),
        },
        runs=runs,
    )


def ensure_processed_hb_preset(compiled: Path) -> None:
    """Discovery may seed a new preset but must preserve existing study decisions."""
    preset = files("fnirs_flow.resources.presets").joinpath("vendor_processed_hb_v1.json")
    content = preset.read_bytes()
    try:
        with (compiled / "processed_hb_preset.json").open("xb") as stream:
            stream.write(content)
    except FileExistsError:
        return
