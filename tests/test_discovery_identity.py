import pytest

from fnirs_flow.data import discovery as d


def test_mne_local_session_and_missing_cache(tmp_path, monkeypatch):
    pytest.importorskip("mne")
    from mne.datasets import fnirs_motor

    root = tmp_path / "cache"
    monkeypatch.setattr(fnirs_motor, "data_path", lambda: root)
    entry = d.DatasetEntry("mne", "motor", "mne_nirs_dataset")
    assert not d._discover_mne_dataset(entry, tmp_path).files
    root.mkdir()
    (root / "sub-01_ses-02_task-motor_run-3.snirf").touch()
    (run,) = d._discover_mne_dataset(entry, tmp_path).subject_session_runs
    assert (run.subject, run.session, run.run, run.task) == ("01", "02", "3", "motor")


def test_inheritance_stays_in_dataset_and_respects_subject_session(tmp_path):
    base = tmp_path / "sub-unrelated" / "study"
    cfg = d.DatasetEntry("s", "Study", "local_bids_nirs")

    def read():
        return d.inspect_local_bids_nirs(cfg, local_root_override=base)

    assert not read().files
    parent = base / "sub-01" / "ses-A" / "nirs"
    parent.mkdir(parents=True)
    recording = parent / "task-go_nirs.snirf"
    recording.touch()
    (parent / "sub-01_events.tsv").touch()
    (parent / "ses-A_task-go_events.tsv").touch()
    (run,) = read().subject_session_runs
    assert (run.subject, run.session, run.events_path) == ("01", "A", "sub-01/ses-A/nirs/ses-A_task-go_events.tsv")
    (base / "task-rest_nirs.snirf").touch()
    assert [r.subject for r in read().subject_session_runs if r.task == "rest"] == [""]
    with pytest.raises(ValueError):
        d._find_bids_events(tmp_path / "unrelated.snirf", {}, base, {})


@pytest.mark.parametrize("name", ["sub-02_task-go", "sub-01_sub-02_task-go", "ses-B_task-go"])
def test_conflicting_bids_entities_fail_closed(tmp_path, name):
    root = tmp_path / "study"
    source = root / "sub-01" / "ses-A"
    source.mkdir(parents=True)
    (source / (name + "_nirs.snirf")).touch()
    with pytest.raises(ValueError, match="BIDS"):
        d.discover_dataset("study", tmp_path / "result", local_root=root)


def test_rerun_with_no_matching_dag_does_not_keep_obsolete_receipt(tmp_path, monkeypatch):
    folder = tmp_path / "compiled"
    folder.mkdir()
    (folder / "execution_dag.json").write_text('{"atoms":[]}')
    evidence = folder / "discovery_atom_artifacts.json"
    evidence.write_text("stale")
    monkeypatch.setattr(d.DatasetRegistry, "get", lambda self, key: d.DatasetEntry(key, "Archive", "archive"))
    assert d.discover_dataset("arch", tmp_path).source.kind == "archive"
    assert not evidence.exists()


def test_ignore_observation_metadata_when_loading_participant_inputs(tmp_path, monkeypatch):
    metadata = tmp_path / "sessions.tsv"
    metadata.write_text("id\ns\n")
    model = d.DataManifest(
        dataset_id="s",
        source=d.DataSource(kind="local_bids_nirs"),
        runtime_local_root=str(tmp_path),
        metadata_tables=[d.MetadataTableReference(path=metadata.name, table_kind="observation")],
    )
    monkeypatch.setattr(d, "inspect_local_bids_nirs", lambda *a, **kw: model)
    dataset = d.discover_dataset("s", tmp_path, local_root=tmp_path)
    assert dataset.metadata_tables[0].table_kind == "observation"
    assert not (tmp_path / "compiled/participant_table.snapshot").exists()
