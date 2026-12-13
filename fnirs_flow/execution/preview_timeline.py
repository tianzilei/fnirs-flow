"""Capture and page the event and signal data of a single guided preview."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from math import ceil, floor, isfinite
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel

from fnirs_flow.adapters.mne_nirs_analysis import stimulus_sample_bounds
from fnirs_flow.data.bids_events import BidsEventAudit

TIMELINE_ARTIFACT = "preview_timeline.json"
TIMELINE_TYPE = "PreviewTimeline"
_INDEX_FILE = "preview_timeline.sqlite3"
_SIGNAL_FILE = "preview_timeline.npy"
_POINT_LIMIT = 2000
_PAGE_SIZE = 100
_RESPONSE_LIMIT = 512 * 1024


class PreviewQC(BaseModel):
    channels: int | None
    flagged_channels: int | None
    representative_status: Literal["pass", "flagged", "unavailable"]
    glm_excluded_channels: int


class PreviewTimelineMetadata(BaseModel):
    schema_version: Literal[1]
    record_id: str
    revision: int
    input_seal: str
    compiled_seal: str
    sfreq: float
    n_samples: int
    time_origin: Literal["first_stored_sample"]
    duration_s: float
    channel: str | None
    signal_stage: Literal["glm_input"]
    signal_unit: Literal["µM"]
    qc: PreviewQC


class PreviewTimelineItem(BaseModel):
    kind: Literal["modeled_event", "excluded_event", "missing", "bad"]
    start_s: float | None
    end_s: float | None
    source_row: int | None = None
    condition: str | None = None
    onset_s: float | None = None
    duration_s: float | None = None
    start_sample: int | None = None
    end_sample: int | None = None
    reason: str = ""


class PreviewPoint(BaseModel):
    sample: int
    value: float
    connected: bool


class PreviewTimelinePage(BaseModel):
    metadata: PreviewTimelineMetadata
    start_s: float
    end_s: float
    items: list[PreviewTimelineItem]
    previous_offset: int | None
    next_offset: int | None
    hbo: list[PreviewPoint]
    hbr: list[PreviewPoint]


def _label(value: str) -> str:
    return value if len(value) <= 256 else value[:255] + "…"


def _event_item(event: BidsEventAudit, sfreq: float, n_samples: int) -> PreviewTimelineItem:
    bounds = None
    if not event.exclusion and event.onset_sample is not None and event.duration_samples is not None:
        bounds = stimulus_sample_bounds(event.onset_sample, event.duration_samples, n_samples)
    if bounds is not None:
        start, end = bounds
        return PreviewTimelineItem(
            kind="modeled_event", start_s=start / sfreq, end_s=end / sfreq,
            start_sample=start, end_sample=end, source_row=event.source_row,
            condition=_label(event.condition), onset_s=event.onset_s, duration_s=event.duration_s,
        )
    coverage = n_samples / sfreq
    start_s = end_s = None
    if event.onset_s is not None:
        start_s = min(coverage, max(0.0, event.onset_s))
        end_s = min(coverage, max(start_s, event.onset_s + (event.duration_s or 0)))
    return PreviewTimelineItem(
        kind="excluded_event", start_s=start_s, end_s=end_s, source_row=event.source_row,
        condition=_label(event.condition), onset_s=event.onset_s, duration_s=event.duration_s,
        reason=event.exclusion or "outside_recording",
    )


def _pair_name(channel: str) -> str:
    return channel.rsplit(" ", 1)[0]


def _signal_intervals(raw: Any, picks: list[int]) -> list[PreviewTimelineItem]:
    if not hasattr(raw, "annotations"):
        return []
    names = {raw.ch_names[index] for index in picks}
    coverage = raw.n_times / raw.info["sfreq"]
    intervals: list[PreviewTimelineItem] = []
    for annotation in raw.annotations:
        description = str(annotation["description"])
        channels = annotation.get("ch_names", ())
        if not description.casefold().startswith("bad") or (channels and not names.intersection(channels)):
            continue
        start = float(annotation["onset"]) - raw.first_time
        end = start + float(annotation["duration"])
        if not isfinite(start) or not isfinite(end) or end < 0 or start > coverage:
            continue
        missing = description.casefold() == "bad_acq_skip"
        intervals.append(PreviewTimelineItem(
            kind="missing" if missing else "bad", start_s=max(0.0, start), end_s=min(coverage, end),
            reason="acquisition_gap" if missing else "bad_annotation",
        ))
    return intervals


class PreviewTimelineCapture:
    """Observe the actual design and fit inputs, within one private preview attempt."""

    def __init__(self) -> None:
        self.events: list[PreviewTimelineItem] = []
        self.intervals: list[PreviewTimelineItem] = []
        self.sfreq: float = 0
        self.n_samples = 0
        self.channel: str | None = None
        self.signal: np.ndarray | None = None
        self.pair_qc: dict[str, bool] = {}
        self.qc = PreviewQC(
            channels=None, flagged_channels=None, representative_status="unavailable", glm_excluded_channels=0,
        )

    def observe(self, operation: str, raw: Any, params: dict[str, Any], result: Any) -> None:
        if operation == "compute_qc":
            self.qc.channels = result.get("n_channels")
            self.qc.flagged_channels = result.get("n_bad_channels")
            for name, flagged in zip(raw.ch_names, result.get("bad_channel_mask", []), strict=False):
                pair = _pair_name(name)
                self.pair_qc[pair] = self.pair_qc.get(pair, False) or flagged
        elif operation == "build_design_matrix":
            self.sfreq, self.n_samples = float(result["sfreq"]), int(result["n_samples"])
            audit = params.get("_bids_event_audit")
            if audit is None:
                # A saved expert flow can supply its own numeric events.
                conditions = {code: name for name, code in params.get("event_id", {}).items()}
                audit = [
                    BidsEventAudit(index, conditions[code], onset / self.sfreq, duration / self.sfreq, onset, duration)
                    for index, (onset, duration, code) in enumerate(params["events"], start=1)
                    if code in conditions
                ]
            self.events = [_event_item(event, self.sfreq, self.n_samples) for event in audit]
        elif operation == "first_level_glm":
            self._capture_signal(raw, result)

    def _capture_signal(self, raw: Any, result: dict[str, Any]) -> None:
        retained = set(result["channel_indices"])
        pairs: dict[str, dict[str, int]] = {}
        for index, (name, chromophore) in enumerate(zip(raw.ch_names, raw.get_channel_types(), strict=True)):
            if chromophore in {"hbo", "hbr"}:
                pairs.setdefault(_pair_name(name), {})[chromophore] = index
        complete_pairs = [name for name, pair in pairs.items() if {"hbo", "hbr"}.issubset(pair)]
        picks: list[int] = []
        if complete_pairs:
            self.channel = min(complete_pairs, key=lambda name: (
                not retained.issuperset(pairs[name].values()), self.pair_qc.get(name, True),
            ))
            pair = pairs[self.channel]
            picks = [pair["hbo"], pair["hbr"]]
            if self.channel in self.pair_qc:
                self.qc.representative_status = "flagged" if self.pair_qc[self.channel] else "pass"
            self.signal = raw.get_data(picks=picks, units={"hbo": "µM", "hbr": "µM"})
        self.intervals = _signal_intervals(raw, picks)
        quality = result.get("data_quality", {})
        excluded = quality.get("excluded_channel_indices", [])
        self.qc.glm_excluded_channels = len(excluded)
        if excluded:
            missing = ~np.isfinite(raw.get_data(picks=excluded)).all(axis=0)
            segments = np.flatnonzero(np.diff(missing, prepend=False, append=False)).reshape(-1, 2)
            self.intervals.extend(PreviewTimelineItem(
                kind="missing", start_s=start / self.sfreq, end_s=end / self.sfreq, reason="nonfinite_glm_input",
            ) for start, end in segments)
        if self.signal is not None:
            for interval in self.intervals:
                if interval.reason == "acquisition_gap" and interval.start_s is not None and interval.end_s is not None:
                    start, end = raw.time_as_index([interval.start_s, interval.end_s], use_rounding=True)
                    self.signal[:, start:end] = np.nan

    def publish(self, outdir: Path, *, record_id: str, revision: int, input_seal: str, compiled_seal: str) -> Path:
        if not self.n_samples or not self.sfreq:
            raise ValueError("The preview produced no GLM time axis.")
        metadata = PreviewTimelineMetadata(
            schema_version=1, record_id=record_id, revision=revision,
            input_seal=input_seal, compiled_seal=compiled_seal,
            sfreq=self.sfreq, n_samples=self.n_samples, duration_s=self.n_samples / self.sfreq,
            time_origin="first_stored_sample", signal_stage="glm_input", channel=self.channel,
            signal_unit="µM", qc=self.qc,
        )
        with closing(sqlite3.connect(outdir / _INDEX_FILE)) as db, db:
            db.execute("CREATE TABLE item (start REAL NOT NULL, end REAL NOT NULL, payload TEXT NOT NULL)")
            db.executemany("INSERT INTO item VALUES (?, ?, ?)", (
                (item.start_s or 0.0, item.end_s or 0.0, item.model_dump_json())
                for items in (self.events, self.intervals) for item in items
            ))
            db.execute("CREATE INDEX item_window ON item (start, end)")
        if self.signal is not None:
            np.save(outdir / _SIGNAL_FILE, self.signal, allow_pickle=False)
        artifact = outdir / TIMELINE_ARTIFACT
        artifact.write_text(metadata.model_dump_json(), encoding="utf-8")
        return artifact


def sample_trace(values: np.ndarray, start: int) -> list[PreviewPoint]:
    finite = np.isfinite(values)
    indices = np.flatnonzero(finite)
    if len(indices) > _POINT_LIMIT:
        # Keep both extrema of each time bucket, plus the first and last finite observations.
        edges = np.linspace(0, len(values), _POINT_LIMIT // 2, dtype=int)
        chosen = {int(indices[0]), int(indices[-1])}
        for left, right in zip(edges[:-1], edges[1:], strict=True):
            block = values[left:right]
            available = np.flatnonzero(finite[left:right])
            if available.size:
                valid = block[available]
                chosen.update((left + int(available[valid.argmin()]), left + int(available[valid.argmax()])))
        indices = np.asarray(sorted(chosen), dtype=np.intp)
    points: list[PreviewPoint] = []
    previous: int | None = None
    for index in indices.tolist():
        connected = previous is not None and bool(finite[previous:index].all())
        points.append(PreviewPoint(sample=start + index, value=float(values[index]), connected=connected))
        previous = index
    return points


def read_preview_timeline(artifact: Path, start_s: float, end_s: float | None, offset: int) -> PreviewTimelinePage:
    metadata = PreviewTimelineMetadata.model_validate_json(artifact.read_bytes())
    end_s = metadata.duration_s if end_s is None else min(end_s, metadata.duration_s)
    if not 0 <= start_s < end_s or offset < 0:
        raise ValueError("The timeline window must overlap the recording.")
    with closing(sqlite3.connect((artifact.parent / _INDEX_FILE).as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute(
            """SELECT payload FROM item
               WHERE (start < ? AND end > ?) OR (start = end AND start BETWEEN ? AND ?)
               ORDER BY start, rowid LIMIT ? OFFSET ?""",
            (end_s, start_s, start_s, end_s, _PAGE_SIZE + 1, offset),
        ).fetchall()
    hbo: list[PreviewPoint] = []
    hbr: list[PreviewPoint] = []
    if metadata.channel is not None:
        signal = np.load(artifact.parent / _SIGNAL_FILE, mmap_mode="r", allow_pickle=False)
        left = max(0, floor(start_s * metadata.sfreq) - 1)
        right = min(metadata.n_samples, ceil(end_s * metadata.sfreq) + 1)
        hbo, hbr = (sample_trace(series[left:right], left) for series in signal)
    page = PreviewTimelinePage(
        metadata=metadata, start_s=start_s, end_s=end_s, hbo=hbo, hbr=hbr,
        items=[PreviewTimelineItem.model_validate_json(row[0]) for row in rows[:_PAGE_SIZE]],
        previous_offset=max(0, offset - _PAGE_SIZE) if offset else None,
        next_offset=offset + _PAGE_SIZE if len(rows) > _PAGE_SIZE else None,
    )
    if len(page.model_dump_json().encode("utf-8")) > _RESPONSE_LIMIT:
        raise ValueError("The preview timeline page exceeds its response limit.")
    return page
