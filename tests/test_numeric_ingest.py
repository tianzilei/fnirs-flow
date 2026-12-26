"""Coverage for event conversion, duplicate reference audit and typed record handling."""

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.adapters.export_parameters import export_parameters
from fnirs_flow.adapters.homer3_export import _map_cbsi_params
from fnirs_flow.data import bids_events as b
from fnirs_flow.data import frozen_events as events
from fnirs_flow.data import frozen_manifest as m
from fnirs_flow.data.tabular import read_delimited_rows
from fnirs_flow.execution import processed_hb_handlers as h
from fnirs_flow.execution import processed_hb_preflight as p
from fnirs_flow.processed_hb.artifacts import read_processed_hb_artifact_mask
from fnirs_flow.processed_hb.io import read_vendor_processed_hb


@pytest.mark.parametrize(
    "row,rate,why",
    [
        (dict(onset=0), 0, "frequency"),
        (dict(onset=0, include="0"), 10, "No included"),
        (dict(onset=0, condition=""), 10, "No task events"),
        (dict(onset=0, duration=-1), 10, "Negative duration"),
        (dict(onset=1e308), 10, "Non-finite timing"),
    ],
)
def test_invalid_bids(row, rate, why):
    with pytest.raises(ValueError, match=why):
        b.parse_event_rows([row], rate, events_path="x")


def test_boundaries(tmp_path):
    with pytest.raises(ValueError):
        b.onset_sample_index(float("nan"), 1)
    timeline, lut = b.parse_event_rows([dict(onset=0.3, duration=0.01)], 10, events_path="test")
    assert timeline[0].tolist() == [3, 1, lut["unknown"]]
    f = tmp_path / "input.tsv"
    f.touch()
    with pytest.raises(ValueError):
        b.read_bids_rows(f, strict=True)
    with pytest.raises(ValueError):
        read_delimited_rows(f)
    assert read_delimited_rows(f, require_header=False) == []
    with pytest.raises(ValueError, match="ARTIFACT_MASK"):
        read_processed_hb_artifact_mask(f, [0.0, 1.0], ["h"], max_time_deviation_s=0.0)
    f.write_text("onset\n1\n")
    with pytest.raises(ValueError, match="missing columns"):
        events.ingest_frozen_events(f, "A")
    f.write_text(
        "fnirs_record_id\tonset\tduration\ttrial_type\twindow_id\tduplicate_of_window\n"
        + "".join(f"A\t0\t1\tcond\t{i}\t{ref}\n" for i, ref in [("x", ""), ("x", ""), ("y", "x"), ("z", "f")])
    )
    result = events.ingest_frozen_events(f, "A")
    assert [e.event_eligible for e in result.events] == [True, False, False, False]
    assert [r["reason_code"] for r in result.audit[1:]] == [
        "DUPLICATE_WINDOW_ID",
        "DUPLICATE_EVENT_AUDIT_ONLY",
        "INVALID_DUPLICATE_REFERENCE",
    ]


def test_source_and_window(tmp_path):
    population = tmp_path / "pop.csv"
    population.write_text("fnirs_record_id\nA\n")
    signal = tmp_path / "source.csv"
    signal.write_text("fnirs_record_id\nX\nX\n")
    with pytest.raises(ValueError, match="duplicate"):
        m.discover_frozen_processed_hb(signal, population)
    signal.write_text("fnirs_record_id\n")
    [run] = m.discover_frozen_processed_hb(signal, population).runs
    assert not run.analysis_included and run.frozen_exclusion_reason == "SIGNAL_PROVENANCE_MISSING"
    w = tmp_path / "windows.txt"
    w.write_text("sample")
    for uri in ("windows.txt", "external-data://sample/windows.txt"):
        assert m._window_reference(dict(window_set_uri=uri), tmp_path / "nested" / "manifest", tmp_path) == (
            str(w.resolve()),
            sha256(w.read_bytes()).hexdigest(),
        )
    for resolver in (m._resolve, p._resolve):
        with pytest.raises(FileNotFoundError):
            resolver("external-data://sample/not_there", tmp_path)
        for root in (None, tmp_path):
            with pytest.raises(FileNotFoundError):
                resolver("not_there", root)


def test_typed_inputs(tmp_path):
    ctx = NS(raw=None, parameters={})
    with pytest.raises(ValueError):
        h.frozen_manifest_discovery_handler(ctx)
    with pytest.raises(ValueError):
        h.read_vendor_processed_hb_handler(ctx)
    with pytest.raises(ValueError):
        h.validate_information_boundary_handler(ctx)
    f = tmp_path / "signal.txt"
    from tests import test_processed_hb_reader_edges as d

    f.write_text("\n" + d.LABELS + d.COLUMNS + d.BODY + "\n")
    assert len(read_vendor_processed_hb(f).time_s) == 3
    ctx.raw = NS(runtime_signal_path=f, signal_uri="external-data://s/signal.txt")
    ctx.parameters = {"encoding": "auto"}
    assert h.ingest_frozen_events_handler(ctx) is ctx.raw
    original = h.read_vendor_processed_hb_handler(ctx)["recording"]
    assert original.hbo.shape == (1, 3)
    for field in [dict(channels=()), dict(hbr=original.hbr.ravel())]:
        with pytest.raises(ValueError):
            replace(original, **field)
    ctx.parameters = {"encoding": "utf-8", "path": f}
    assert h.read_vendor_processed_hb_handler(ctx)["provenance"].sha256 == original.provenance.sha256


def test_preset_resource_and_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(p, "__file__", str(tmp_path / "package/execution/pre.py"))
    preset, path = p._load_preset(tmp_path)
    assert preset and path.is_file()
    f = tmp_path / "events.tsv"
    f.write_text("changed\n")
    manifest = NS(events_uri=str(f), contrast_matrix_uri="", frozen_input_sha256={"events": "0" * 64})
    monkeypatch.setattr(p, "_load_manifest", lambda *a: manifest)
    monkeypatch.setattr(p, "check_frozen_preset", lambda preset: None)
    with pytest.raises(ValueError, match="HASH_MISMATCH:events"):
        p.load_run_context(tmp_path, tmp_path, None)


def test_empty_config_and_defaults():
    assert export_parameters(dict(type="optical_density", config=None)) == ("optical_density", {})
    for config in ([], dict(parameters=[])):
        with pytest.raises(ValueError, match="object"):
            export_parameters(dict(type="filtering", config=config))
    assert _map_cbsi_params({})[1] == []
