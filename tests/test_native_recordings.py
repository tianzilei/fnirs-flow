"""Synthetic measurements only. Exercise non-contiguous IDs and event time origins."""

import json
import warnings
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.data.bids_events import parse_bids_events_tsv
from fnirs_flow.data.discovery import inspect_local_bids_nirs
from fnirs_flow.data.registry import DatasetEntry
from fnirs_flow.execution.task_inputs import parse_task_events


def _file(folder: Path, **overrides):
    io = pytest.importorskip("scipy.io")
    folder.mkdir(exist_ok=True)
    source = folder / "example.nirs"
    n = 1250
    probe = dict(
        SpatialUnit="cm", Lambda=[860, 740],
        SrcPos=[[0, 0, 0], [1, 0, 0]],
        DetPos=[[0, 3, 0], [0, 2, 0], [1, 3, 0]],
        MeasList=[[2, 3, 1, 1], [1, 1, 1, 2], [1, 1, 1, 1], [2, 3, 1, 2]],
        MeasListAct=[1] * 4,
    )
    s = np.zeros((n, 6))
    s[0:2, 4] = 1
    s[30:33, 1] = 1
    s[1001, [1, 5]] = 1
    values = dict(SD=probe, s=s, d=np.arange(1, n * 4 + 1).reshape(n, 4), t=3.25 + np.arange(n) * 0.256)
    values.update(overrides)
    io.savemat(source, values)
    return source


def test_native_discovery_and_embedded_events(tmp_path):
    source = _file(tmp_path)
    for ext in (".hdr", ".wl1", ".wl2", ".zip"):
        source.with_suffix(ext).touch()
    (tmp_path / "._example.nirs").touch()
    other = _file(tmp_path / "another")
    entry = DatasetEntry("native", "native", "local_bids_nirs")
    manifest = inspect_local_bids_nirs(entry, local_root_override=tmp_path)
    runs = manifest.subject_session_runs
    assert len(runs) == 2 and len({r.run for r in runs}) == 2
    assert all(r.events_path == r.relative_path and not r.subject for r in runs)
    events, ids = parse_task_events(str(source), 3.90625)
    assert ids == {"M5": 1, "M2": 2, "M6": 3}
    assert events.tolist() == [[0, 0, 1], [30, 0, 2], [1001, 0, 2], [1001, 0, 3]]
    other.unlink()
    for ext in (".hdr", ".wl1", ".wl2"):
        other.with_suffix(ext).touch()
    (tmp_path / "example_events.tsv").write_text("onset\tduration\ttrial_type\n0\t6\ttone\n")
    runs = inspect_local_bids_nirs(entry, local_root_override=tmp_path).subject_session_runs
    assert {r.events_path for r in runs} == {"example_events.tsv", "another/example.hdr"}


def test_onset_float_boundary_preserves_fractional_policy(tmp_path):
    path = tmp_path / "events.tsv"
    path.write_text("onset\tduration\ttrial_type\n256.256\t0\tA\n0.5\t1\tB\n")
    events, _ = parse_bids_events_tsv(str(path), 3.90625)
    assert events[:, 0].tolist() == [1001, 1]


def test_matlab_direct_and_staged_roundtrip(tmp_path):
    pytest.importorskip("mne")
    pytest.importorskip("h5py")
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter
    from fnirs_flow.cli_parser import main
    from fnirs_flow.execution.recording_timeline import read_recording_timeline

    source = _file(tmp_path / "input")
    original = source.read_bytes()
    raw = MneNirsAdapter().read_run(source)
    assert raw.ch_names == ["S1_D1 740", "S1_D1 860", "S2_D3 740", "S2_D3 860"]
    np.testing.assert_allclose(raw.info["chs"][2]["loc"][6:9], [0.01, 0.03, 0])
    np.testing.assert_array_equal(raw.get_data()[:, 0], [2, 3, 4, 1])
    assert read_recording_timeline(source, "test", 0, 0, 2).sample_count == 1250
    out = tmp_path / "prepared"
    cmd = ["prepare-nirs", str(source.parent), "--outdir", str(out), "--duration", "M2=6", "--split-marker", "M2"]
    assert main(cmd) == 0
    assert main(cmd) == 1
    snirf = next(out.rglob("*.snirf"))
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Extraction of measurement date", category=RuntimeWarning)
        staged = MneNirsAdapter().read_run(snirf)
    assert raw.ch_names == staged.ch_names
    np.testing.assert_array_equal(raw.get_data(), staged.get_data())
    rows, ids = parse_bids_events_tsv(str(next(out.rglob("*events.tsv"))), 3.90625)
    assert list(ids) == ["M5", "M2_1", "M2_2", "M6"]
    assert rows[:, 1].tolist() == [0, 23, 23, 0]
    assert source.read_bytes() == original


def test_durations_require_unique_code_and_time_match(tmp_path):
    io = pytest.importorskip("scipy.io")
    from fnirs_flow.application.guided_task import guided_input_seal

    source = _file(tmp_path)
    initial = guided_input_seal(source, source)
    condition = tmp_path / "Conditions" / "example_cond.dat"
    condition.parent.mkdir()
    events = dict(names=["condition5", "condition2", "condition2", "condition6"], units="seconds",
                  onsets=[0, 7.7, 256.3, 256.3], durations=[1, 2, 3, 4])
    io.savemat(condition, {"events": events})
    assert guided_input_seal(source, source) != initial
    parsed, _ = parse_task_events(str(source), 3.90625)
    assert parsed[:, 1].tolist() == [4, 8, 12, 16]
    events["onsets"][0] = 7.7
    io.savemat(condition, {"events": events})
    with pytest.warns(RuntimeWarning, match="unverified_condition_table"):
        parsed, _ = parse_task_events(str(source), 3.90625)
    assert not parsed[:, 1].any()


def test_native_unverified_geometry_and_partial_failure(tmp_path):
    io = pytest.importorskip("scipy.io")
    pytest.importorskip("h5py")
    from fnirs_flow.acquisition.matlab_nirs import read_matlab_nirs
    from fnirs_flow.cli_parser import main

    source = _file(tmp_path / "source")
    probe = io.loadmat(source, simplify_cells=True)["SD"]
    probe.pop("SpatialUnit")
    other = _file(source.parent / "invalid", SD=probe)
    with pytest.raises(ValueError, match="NIRS_SPATIAL_UNIT"):
        read_matlab_nirs(other)
    read_matlab_nirs(other, position_unit="mm")
    out = tmp_path / "out"
    assert main(["prepare-nirs", str(source.parent), "--outdir", str(out)]) == 1
    assert sorted(r["status"] for r in json.loads((out / "recordings.json").read_text())) == ["error", "ok"]
    assert len(list(out.rglob("*.snirf"))) == 1


def test_malformed_measurements_and_time(tmp_path):
    io = pytest.importorskip("scipy.io")
    from fnirs_flow.acquisition.matlab_nirs import read_matlab_nirs

    source = _file(tmp_path)
    probe = io.loadmat(source, simplify_cells=True)["SD"]
    probe["MeasListAct"][1] = 0
    with pytest.raises(ValueError, match="NIRS_PAIRING"):
        read_matlab_nirs(_file(tmp_path, SD=probe))
    with pytest.raises(ValueError, match="NIRS_TIME"):
        read_matlab_nirs(_file(tmp_path, t=np.ones(1250)))
    with pytest.raises(ValueError, match="NIRS_MARKERS"):
        read_matlab_nirs(_file(tmp_path, s=np.full(1250, 2)))



def test_nirx_frame_origin_is_decided_by_evidence(tmp_path):
    mne = pytest.importorskip("mne")
    io = pytest.importorskip("scipy.io")
    from fnirs_flow.acquisition.nirx_events import reconcile_nirx

    raw = mne.io.RawArray(np.ones((1, 500)), mne.create_info(["ch"], 4), verbose=False)
    hdr = tmp_path / "stream.hdr"
    hdr.with_suffix(".evt").write_text("41 0 0 1\n")
    raw = reconcile_nirx(raw, hdr)
    np.testing.assert_allclose(raw.annotations.onset, [10.25])
    assert not raw._fnirs_flow_native["frame_base_verified"]
    condition = tmp_path / "Conditions" / "stream_cond.dat"
    condition.parent.mkdir()
    io.savemat(condition, {"events": dict(names="condition4", onsets=10, durations=7, units="seconds")})
    raw = reconcile_nirx(raw, hdr, normalized_markers=True)
    np.testing.assert_allclose(raw.annotations.onset, [10])
    np.testing.assert_allclose(raw.annotations.duration, [7])
    assert list(raw.annotations.description) == ["M4"]
    assert raw._fnirs_flow_native["frame_base"] == 1
    assert raw._fnirs_flow_native["frame_base_verified"]


def test_prepared_no_markers_and_corrupt_file_are_isolated(tmp_path):
    pytest.importorskip("h5py")
    from fnirs_flow.cli_parser import main

    source = _file(tmp_path / "raw", s=np.zeros(1250))
    (source.parent / "broken.nirs").write_bytes(b"")
    out = tmp_path / "converted"
    assert main(["prepare-nirs", str(source.parent), "--outdir", str(out)]) == 1
    rows = json.loads((out / "recordings.json").read_text())
    assert rows[0]["status"] == "error" and rows[1]["events"] == 0
    assert not list(out.rglob("*events.tsv"))


def test_unrelated_sidecar_cannot_escape_recording(tmp_path):
    from fnirs_flow.data.native import native_files

    source = tmp_path / "record.nirs"
    source.touch()
    external = tmp_path / "outside"
    external.mkdir()
    (external / "record_cond.dat").touch()
    (tmp_path / "Conditions").symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="NATIVE_SIDECAR"):
        native_files(source)

def test_recording_boundary_keeps_negative_impulses_out_and_clips_blocks(tmp_path):
    from fnirs_flow.adapters.mne_nirs_analysis import stimulus_sample_bounds

    path = tmp_path / "events.tsv"
    path.write_text("onset\tduration\ttrial_type\n"
                    "-0.125\t0\tA\n-0.125\t0.125\tA\n-0.125\t0.625\tA\n"
                    "-0.00000000001\t0\tA\n0\t0\tA\n-0.125\t0.126\tA\n")
    audit = []
    events, _ = parse_bids_events_tsv(str(path), 3.90625, audit=audit)
    assert events[:, 0].tolist() == [-1, -1, -1, -1, 0, -1]
    assert [(r.onset_sample, r.duration_samples) for r in audit] == [tuple(event[:2]) for event in events]
    assert [stimulus_sample_bounds(i, d, 20) for i, d, _ in events] == [None, None, (0, 2), None, (0, 1), (0, 1)]


def test_conversion_tracks_companion_settings_and_outputs(tmp_path):
    from hashlib import sha256

    io = pytest.importorskip("scipy.io")
    pytest.importorskip("h5py")
    from fnirs_flow.cli_parser import main

    source = _file(tmp_path / "input")
    table = source.parent / "Conditions" / "example_cond.dat"
    table.parent.mkdir()
    rows = []
    for duration in (1, 12):
        events = dict(names=["condition5", "condition2", "condition2", "condition6"], units="seconds",
                      onsets=[0, 7.7, 256.3, 256.3], durations=[duration, 2, 3, 4])
        io.savemat(table, {"events": events})
        out = tmp_path / f"result-{duration}"
        assert main(["prepare-nirs", str(source), "--outdir", str(out), "--duration", "M2=9",
                     "--split-marker", "M2"]) == 0
        row, = json.loads((out / "recordings.json").read_text())
        assert row["source_sha256"] == sha256(source.read_bytes()).hexdigest()
        assert row["sidecar_sha256"] == {"Conditions/example_cond.dat": sha256(table.read_bytes()).hexdigest()}
        assert row["parameters"] == {"position_unit": "cm", "position_unit_override": None,
                                     "duration_defaults_s": {"M2": 9.0}, "split_markers": ["M2"]}
        artifacts = sorted((out / row["key"]).iterdir())
        assert {p.suffix for p in artifacts} == {".snirf", ".tsv"}
        assert row["output_sha256"] == {p.name: sha256(p.read_bytes()).hexdigest() for p in artifacts}
        rows.append(row)
    assert rows[0]["sidecar_sha256"] != rows[1]["sidecar_sha256"]
    assert rows[0]["output_sha256"] != rows[1]["output_sha256"]


def test_native_only_inherits_bids_tables_for_its_task(tmp_path):
    source = _file(tmp_path)
    other = tmp_path / "sub-01_task-hand.nirs"
    other.write_bytes(source.read_bytes())
    entry = DatasetEntry("native", "native", "local_bids_nirs")

    def selected():
        runs = inspect_local_bids_nirs(entry, local_root_override=tmp_path).subject_session_runs
        return {run.relative_path: run.events_path for run in runs}

    for name in ("example_events.tsv", "example_task-hand_events.tsv", "task-foot_events.tsv"):
        (tmp_path / name).write_text("onset\tduration\ttrial_type\n1\t3\tOTHER\n")
    assert selected() == {source.name: "example_events.tsv", other.name: other.name}
    (tmp_path / "task-hand_events.tsv").touch()
    assert selected()[other.name] == "task-hand_events.tsv"
    (tmp_path / "sub-01_task-hand_events.tsv").touch()
    assert selected()[other.name] == "sub-01_task-hand_events.tsv"


def test_matlab_jitter_preserves_frame_in_direct_and_staged_events(tmp_path):
    pytest.importorskip("h5py")
    from fnirs_flow.acquisition.matlab_nirs import matlab_events
    from fnirs_flow.cli_parser import main

    t = np.arange(1250) / 10
    t[30] -= 4e-8
    source = _file(tmp_path / "raw", t=t)
    assert matlab_events(source)[1]["raw_time_s"] == t[30]
    events, _ = parse_task_events(str(source), 10)
    assert events[1, 0] == 30
    assert parse_task_events(str(source), 5)[0][1, 0] == 15
    out = tmp_path / "converted"
    assert main(["prepare-nirs", str(source), "--outdir", str(out)]) == 0
    staged, _ = parse_bids_events_tsv(str(next(out.rglob("*events.tsv"))), 10)
    np.testing.assert_array_equal(staged, events)


@pytest.mark.parametrize("with_tri", [True, False])
def test_nirx_placeholder_is_not_a_measured_duration(tmp_path, monkeypatch, with_tri):
    mne = pytest.importorskip("mne")
    io = pytest.importorskip("scipy.io")
    header = tmp_path / "demo.hdr"
    header.touch()
    if with_tri:
        header.with_suffix(".tri").touch()
    raw = mne.io.RawArray(np.ones((1, 500)), mne.create_info(["ch"], 10), verbose=False)
    raw.set_annotations(mne.Annotations([1., 2.], [3., 1.], ["BAD_SATURATED", "3.0"]))
    monkeypatch.setattr(mne.io, "read_raw_nirx", lambda *args, **kwargs: raw)
    assert parse_task_events(str(header), 10)[0].tolist() == [[20, 0, 1]]
    assert raw.annotations.duration.tolist() == [3., 0.]
    table = tmp_path / "Conditions" / "demo_cond.dat"
    table.parent.mkdir()
    io.savemat(table, {"events": dict(names="condition3", onsets=2, durations=1, units="seconds")})
    assert parse_task_events(str(header), 10)[0].tolist() == [[20, 10, 1]]


def test_invalid_matlab_struct_does_not_abort_batch(tmp_path):
    pytest.importorskip("h5py")
    from fnirs_flow.cli_parser import main

    inputs, out = tmp_path / "input", tmp_path / "converted"
    _file(inputs, d=np.array([[{"noise": "invalid"}]]))
    _file(inputs / "ok")
    assert main(["prepare-nirs", str(inputs), "--outdir", str(out)]) == 1
    bad, good = json.loads((out / "recordings.json").read_text())
    assert bad["status"] == "error" and "NIRS_INTENSITY: d" in bad["error"]
    assert good["status"] == "ok" and len(list(out.rglob("*.snirf"))) == 1


def test_aurora_header_uses_recording_stem_for_discovery_cli_and_companions(tmp_path):
    from fnirs_flow.cli_recordings import _records
    from fnirs_flow.data.native import native_files

    header = tmp_path / "run_config.hdr"
    for suffix in ("_config.hdr", "_config.json", ".wl1", ".wl2", ".tri"):
        (tmp_path / ("run" + suffix)).touch()
    table = tmp_path / "Conditions" / "run_cond.dat"
    table.parent.mkdir()
    table.touch()
    entry = DatasetEntry("native", "native", "local_bids_nirs")

    def runs():
        return inspect_local_bids_nirs(entry, local_root_override=tmp_path).subject_session_runs

    assert _records(tmp_path, convert=False) == [header]
    assert table in native_files(header)
    assert [(r.relative_path, r.events_path) for r in runs()] == [(header.name, header.name)]
    (tmp_path / "run_events.tsv").touch()
    assert runs()[0].events_path == "run_events.tsv"
    matlab = tmp_path / "run.nirs"
    matlab.touch()
    assert _records(tmp_path, convert=False) == [matlab]
    assert [r.relative_path for r in runs()] == [matlab.name]
