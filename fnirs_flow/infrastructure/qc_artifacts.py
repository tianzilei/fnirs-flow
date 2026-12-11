"""Locate the recording-level QC files saved by the analysis adapter."""

from collections.abc import Iterator
from pathlib import Path

from fnirs_flow.infrastructure.filesystem import is_visible_data_file


def iter_recording_qc_files(outdir: Path, *, include_channels: bool = False) -> Iterator[Path]:
    for root in (outdir, outdir / "compiled"):
        for path in root.glob("sub-*/**/*_desc-*"):
            summary = path.name.endswith(("_desc-qc_summary.json", "_qc_summary.json"))
            channels = include_channels and path.name.endswith("_qc_channels.tsv")
            if (summary or channels) and is_visible_data_file(path, root=root):
                yield path
