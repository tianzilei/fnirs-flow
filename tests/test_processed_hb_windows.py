"""Regression coverage for per-record windows and vendor channel identities."""
import csv
import gzip
import hashlib
import json
import shutil
import zipfile
from pathlib import Path

import numpy as np
import pytest

from fnirs_flow.data.frozen_manifest import discover_frozen_processed_hb
from fnirs_flow.execution.processed_hb_pipeline import dry_run_processed_hb, run_processed_hb
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.exporters.package_importer import import_package, rerun_package
from fnirs_flow.processed_hb import (
    evaluate_processed_hb_window_qc,
    ingest_frozen_window_set,
    join_channel_annotation_table,
    read_processed_hb_artifact_mask,
)
from fnirs_flow.processed_hb.identity import canonical_channel_id, parse_channel_number
from tests.package_inputs import write_package_inputs


def _annotation(name, number):
    return dict(channel_id=name, vendor_channel_number=number, source_id=f'S{number}',
                detector_id=f'D{number}', source_detector_pair=f'S{number}-D{number}',
                aal_label='Frontal_L', roi_label='frontal', laterality='left',
                localization_method='fixture', mapping_source='fixture', probe_role='subject_re',
                mni_x=1, mni_y=2, mni_z=3, mapping_version='fixture_v1')


@pytest.mark.parametrize('value', ['ch-1', 'ch_1', 'ch001', 'ch1', 'channel 1', '\u901a\u90531', 1, '1'])
def test_vendor_channel_number_aliases(value):
    assert parse_channel_number(value) == 1
    assert canonical_channel_id(1) == 'ch001'
    joined = join_channel_annotation_table([_annotation(value, 1)], ['ch001'])
    assert joined.rows[0]['channel_id'] == 'ch001'


@pytest.mark.parametrize('value', ['ch0', 'ch1/ch2', 'unknown', -1, True, 1.5, None])
def test_unknown_channel_id_rejected(value):
    assert parse_channel_number(value) is None
    with pytest.raises(ValueError):
        join_channel_annotation_table([_annotation(value, 1)], ['ch001'])


@pytest.mark.parametrize('rows,channels', [
    ([_annotation('ch-1', 1), _annotation('ch001', 1)], ['ch001', 'ch002']),
    ([_annotation('ch-2', 1)], ['ch001']),
    ([_annotation('ch001', 1)], ['ch001', 'ch-1']),
    ([_annotation('ch001', 1)], ['ch002']),
    ([_annotation('ch001', 1), _annotation('ch002', 2)], ['ch001']),
])
def test_annotation_identity_fails_closed(rows, channels):
    with pytest.raises(ValueError):
        join_channel_annotation_table(rows, channels)


def test_legacy_mask_channels_align_in_recording_order_and_feed_window_qc(tmp_path):
    mask = tmp_path / 'mask.csv'
    mask.write_text('time_s,ch-2,ch-1\n0,1,0\n1,0,0\n2,0,0\n')
    sidecar = read_processed_hb_artifact_mask(mask, [0, 1, 2], ['ch001', 'ch002'], max_time_deviation_s=0)
    assert sidecar.mask.tolist() == [[False, True], [False, False], [False, False]]
    recording = dict(time_s=np.arange(3), hbo=np.ones((3, 2)), hbr=np.ones((3, 2)),
                     channel_names=['ch001', 'ch002'])
    annotations = join_channel_annotation_table([_annotation('ch-1', 1), _annotation('ch-2', 2)],
                                               recording['channel_names'])
    windows = ingest_frozen_window_set({'windows': [dict(window_id='t6', start_s=0, end_s=3)]})
    qc = evaluate_processed_hb_window_qc(recording, windows, annotations, sidecar.mask,
                                      min_valid_sample_fraction=0.6)
    assert all(row['qc_status'] == 'pass' for row in qc)
    assert [row['valid_sample_count'] for row in qc] == [3, 2]


@pytest.mark.parametrize('header', ['ch-1,ch001', 'unknown,ch002', 'ch001,ch003', 'ch001'])
def test_mask_channel_identity_fails_closed(tmp_path, header):
    path = tmp_path / 'mask.csv'
    path.write_text('time_s,' + header + '\n0,0,0\n')
    with pytest.raises(ValueError, match='ARTIFACT_MASK_CHANNEL_MISMATCH'):
        read_processed_hb_artifact_mask(path, [0], ['ch001', 'ch002'], max_time_deviation_s=0)


def _write_table(path, rows, delimiter=','):
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), delimiter=delimiter)
        writer.writeheader()
        writer.writerows(rows)


def _project(tmp_path, window_values, *, column='window_set_uri', source='population', models=None):
    compiled = tmp_path / 'compiled'
    compiled.mkdir()
    t = np.arange(0, 170, 0.5)
    signal = tmp_path / 'signal.txt'
    with signal.open('w') as f:
        f.write(
            'Points=340\nChannels=2\nTime(sec)\tTask\tMark\tCount'
            '\tCH1 oxyHb\tCH1 deoxyHb\tCH1 totalHb\tCH2 oxyHb\tCH2 deoxyHb\tCH2 totalHb\n'
        )
        for i, time in enumerate(t):
            a, b = 2 + np.sin(time / 12), 2 + np.cos(time / 15)
            f.write(f'{time}\t0\t0\t{i}\t{a}\t{b}\t{a+b}\t{a+1}\t{b+1}\t{a+b+2}\n')
    mask = tmp_path / 'mask.csv'
    _write_table(mask, [dict(time_s=time, **{'ch-1': 0, 'ch-2': 0}) for time in t])
    signals, pops, events = [], [], []
    for i, value in enumerate(window_values):
        rid = f'F{i}'
        uri = str(tmp_path / f'window{i}.json')
        if isinstance(value, tuple):
            Path(uri).write_text(json.dumps({'windows': [dict(window_id='t6', start_s=value[0], end_s=value[1])]}))
        elif value == 'invalid':
            Path(uri).write_text('{broken json')
        elif value == 'empty':
            uri = ''
        signals.append(dict(fnirs_record_id=rid, fnirs_signal_path=str(signal), channel_count=2))
        pops.append(dict(fnirs_record_id=rid, record_pair_id=rid, linked_record_id=rid,
                         analysis_included='true', event_primary_eligible='true', artifact_mask_uri=str(mask)))
        (pops[-1] if source == 'population' else signals[-1])[column] = uri
        for k, onset in enumerate([5, 55, 105]):
            events.append(dict(fnirs_record_id=rid, onset=onset, duration=2,
                               trial_type=f'e{k}', window_id=f'e{k}'))
    sp, pp, ep = (tmp_path / n for n in ['signals.csv', 'population.csv', 'events.tsv'])
    _write_table(sp, signals)
    _write_table(pp, pops)
    _write_table(ep, events, '\t')
    contrast = tmp_path / 'contrast.csv'
    _write_table(contrast, [dict(model_id=model, contrast_id='test', regressor=reg, weight=1)
                            for model, reg in [
                                ('glm_conditions_canonical_td_v1', 'e0__canonical'),
                                ('fir_post_event_0_30_10s_v1', 'offset__0_10s'),
                                ('glm_event_order_linear_canonical_td_v1', 'events__canonical')]])
    manifest = discover_frozen_processed_hb(sp, pp, events_uri=str(ep), contrast_matrix_uri=str(contrast))
    (compiled / 'data_manifest.json').write_text(manifest.model_dump_json())
    mapping = tmp_path / 'mapping.csv'
    _write_table(mapping, [_annotation('ch-1', 1), _annotation('ch-2', 2)])
    preset_path = Path(__file__).resolve().parents[1] / 'configs/presets/vendor_processed_hb_v1.json'
    preset = json.loads(preset_path.read_text())
    preset.update(scientific_parameters_frozen=True, channel_annotation_path=str(mapping),
                  expected_channel_count=2, windows=[dict(window_id='static', start_s=0, end_s=10)])
    preset['time_regularization'].update(max_duplicate_fraction=0, max_jitter_abs_s=.005,
                                        max_jitter_relative=.1, max_interpolation_deviation_s=.03)
    preset['design_gates'] = dict(condition_number_max=1e12, minimum_residual_df=1)
    if models is not None:
        preset['models'] = models
    for section, values in {
        'solver_config': dict(rho_bound=.99, ar_max_iterations=100, ar_tolerance=1e-6,
                              huber_c=1.345, irls_max_iterations=50, irls_beta_tolerance=1e-8,
                              irls_weight_tolerance=1e-8, minimum_effective_weight=.05),
        'covariance_config': dict(covariance_symmetry_atol=1e-8, covariance_symmetry_rtol=1e-6,
                                  covariance_psd_tolerance=1e-8),
        'qc_gates': dict(hbt_absolute_tolerance=5e-6, hbt_exceedance_fraction_max=.01,
                         whitening_improvement_min=0, low_weight_fraction_max=.5, event_coverage_tolerance_s=1),
    }.items():
        preset[section].update(values)
    (compiled / 'processed_hb_preset.json').write_text(json.dumps(preset))
    result = run_processed_hb(compiled, tmp_path)
    root = Path(result['derivatives'])
    with gzip.open(root / 'processed_hb_window_features/channel_window_features.csv.gz', 'rt') as f:
        features = list(csv.DictReader(f))
    with (root / 'exclusion_manifest.csv').open() as f:
        exclusions = list(csv.DictReader(f))
    return result, features, exclusions


@pytest.mark.parametrize('column,source', [(column, source) for column in ['window_set_uri', 'window_set_path']
                                                for source in ['population', 'signal']])
def test_per_record_window_sets_override_static_preset(tmp_path, column, source):
    result, features, exclusions = _project(tmp_path, [(20, 30), (40, 50)], column=column, source=source)
    assert result['successful_record_pairs'] == 2
    assert not exclusions
    assert {(r['fnirs_record_id'], r['window_id'], float(r['window_start_s']), float(r['window_end_s']))
            for r in features} == {('F0', 't6', 20, 30), ('F1', 't6', 40, 50)}
    assert all(r['qc_status'] == 'pass' for r in features)


@pytest.mark.parametrize('bad', ['missing', 'invalid'])
def test_invalid_record_window_set_only_excludes_window_features(tmp_path, bad):
    result, features, exclusions = _project(tmp_path, [bad, (40, 50)])
    assert result['successful_record_pairs'] == 2
    invalid = [r for r in exclusions if r['reason_code'] == 'WINDOW_SET_INVALID']
    assert len(invalid) == 1 and invalid[0]['stage'] == 'window_qc'
    assert {r['fnirs_record_id'] for r in features} == {'F1'}


def test_empty_window_uri_falls_back_to_static_preset(tmp_path):
    result, features, exclusions = _project(tmp_path, ['empty'])
    assert result['successful_record_pairs'] == 1 and not exclusions
    assert {r['window_id'] for r in features} == {'static'}


def test_portable_windows_reproduce_per_record_features_after_relink(tmp_path):
    source = tmp_path / 'original'
    source.mkdir()
    _, features, _ = _project(source, [(20, 30), (40, 50)])
    write_package_inputs(source / 'compiled')
    frozen = source / 'frozen_inputs'
    frozen.mkdir()
    for local, member in {
        'signals.csv': 'fnirs_signal_provenance.csv',
        'population.csv': 'analysis_population_manifest.csv',
        'events.tsv': 'fnirs_events.tsv',
        'contrast.csv': 'contrast_matrix.csv',
    }.items():
        shutil.copyfile(source / local, frozen / member)

    package = export_package(source, tmp_path / 'portable.fnirsflow.zip')
    with zipfile.ZipFile(package) as archive:
        runs = json.loads(archive.read('data_manifest.json'))['runs']
        for i, run in enumerate(runs):
            content = (source / f'window{i}.json').read_bytes()
            digest = hashlib.sha256(content).hexdigest()
            assert run['window_set_sha256'] == digest
            assert run['window_set_uri'] == f'frozen_inputs/windows/{digest}.json'
            assert archive.read(run['window_set_uri']) == content
    assert runs[0]['window_set_uri'] != runs[1]['window_set_uri']

    new_data = tmp_path / 'rebound_data'
    new_data.mkdir()
    for name in ('signal.txt', 'mask.csv'):
        (source / name).rename(new_data / name)
    shutil.rmtree(source)
    imported = tmp_path / 'imported'
    import_package(package, imported, relink_data=True, data_root=new_data)
    rerun = rerun_package(imported)
    assert rerun['successful_runs'] == 2
    result = imported / 'derivatives/processed_hb_first_level'
    with gzip.open(result / 'processed_hb_window_features/channel_window_features.csv.gz', 'rt') as stream:
        replayed = list(csv.DictReader(stream))
    # The packaged annotation table has its own byte-level checksum.
    assert [{k: v for k, v in row.items() if k != 'mapping_sha256'} for row in replayed] == [
        {k: v for k, v in row.items() if k != 'mapping_sha256'} for row in features
    ]

    changed = imported / runs[0]['window_set_uri']
    changed.write_text(changed.read_text().replace('20,', '21,'))
    rerun = rerun_package(imported)
    assert rerun['successful_runs'] == 2
    with (result / 'exclusion_manifest.csv').open() as stream:
        failures = list(csv.DictReader(stream))
    assert [(row['fnirs_record_id'], row['reason_code']) for row in failures] == [('F0', 'WINDOW_SET_INVALID')]
    assert 'SHA-256 mismatch' in failures[0]['message']


def test_requested_single_model_counts_as_a_successful_record(tmp_path):
    model_id = 'fir_post_event_0_30_10s_v1'
    result, _, exclusions = _project(tmp_path, [(20, 30)], models=[model_id])
    assert result['successful_record_pairs'] == 1
    assert not exclusions
    estimates = Path(result['derivatives']) / 'first_level_glm_estimates.csv'
    with estimates.open() as stream:
        assert {row['model_id'] for row in csv.DictReader(stream)} == {model_id}
    preview = dry_run_processed_hb(tmp_path / 'compiled')
    assert preview['records'][0]['expected_models'] == 1
    assert preview['records'][0]['expected_series_fits'] == 4
    assert list(preview['estimands']) == [model_id]
    report = json.loads(Path(result['artifacts']['analysis_manifest']).read_text())
    assert report['requested_models'] == [model_id]
    assert report['available_record_pairs_by_model_chromophore'] == {f'{model_id}:hbo': 1, f'{model_id}:hbr': 1}


def test_annotation_alignment_uses_vendor_numbers_not_positions():
    joined = join_channel_annotation_table([_annotation('ch-1', 1), _annotation('channel 2', 2)],
                                           ['ch002', 'ch001'])
    assert [row['vendor_channel_number'] for row in joined] == [2, 1]
    assert [row['source_id'] for row in joined] == ['S2', 'S1']


@pytest.mark.parametrize('number', [0, -1, True, 1.5, '1'])
def test_canonical_channel_id_requires_positive_integer(number):
    with pytest.raises(ValueError):
        canonical_channel_id(number)


def test_filtered_rerun_retains_only_selected_generated_artifacts(tmp_path):
    from fnirs_flow.execution.errors import ExecutionCancelledError

    first, _, _ = _project(tmp_path, [(20, 30), (30, 40)], models=['fir_post_event_0_30_10s_v1'])
    compiled = tmp_path / 'compiled'
    path = compiled / 'data_manifest.json'
    manifest = json.loads(path.read_text())
    for i, run in enumerate(manifest['runs']):
        run.update(subject_id=f'sub-{i}', session_id=f'ses-{i}')
    path.write_text(json.dumps(manifest))
    selected = dry_run_processed_hb(compiled, participant_labels=['0'], session_labels=['ses-0'])
    assert [r['fnirs_record_id'] for r in selected['records']] == ['F0']
    with pytest.raises(ValueError, match='No processed-Hb records'):
        dry_run_processed_hb(compiled, participant_labels=['0'], session_labels=['1'])
    root = Path(first['derivatives'])
    report = root / 'analysis_manifest.json'
    before = report.read_bytes()
    assert any('F1' in name for name in json.loads(before)['output_artifact_sha256'])
    with pytest.raises(ExecutionCancelledError):
        run_processed_hb(compiled, tmp_path, cancel_check=lambda: True)
    assert report.read_bytes() == before
    result = run_processed_hb(compiled, tmp_path, participant_labels=['sub-0'])
    assert result['record_statuses'] == {'F0': 'completed'}
    assert not any('F1' in name for name in json.loads(report.read_bytes())['output_artifact_sha256'])
    assert not list(root.rglob('*F1*'))


def test_excluded_run_is_skipped_and_cancellation_reaches_pipeline(tmp_path, monkeypatch):
    from fnirs_flow.application import execution_use_cases as execution
    from fnirs_flow.execution.errors import ExecutionCancelledError
    from fnirs_flow.infrastructure.project_store import ProjectStore

    store = ProjectStore(tmp_path / 'projects')
    pid = store.create('Counts').id
    work = store.get_output_dir(pid)
    work.mkdir(parents=True, exist_ok=True)
    _project(work, [(20, 30), (30, 40)], models=['fir_post_event_0_30_10s_v1'])
    path = work / 'compiled/data_manifest.json'
    manifest = json.loads(path.read_text())
    manifest['runs'][1]['analysis_included'] = False
    path.write_text(json.dumps(manifest))
    updates = {}
    monkeypatch.setattr(execution, 'validate_project_execution', lambda *args: True)
    monkeypatch.setattr(execution, 'create_snapshot', lambda *args: None)
    monkeypatch.setattr(store, 'update_state', lambda pid, **fields: updates.update(fields))
    with pytest.raises(ExecutionCancelledError):
        execution.execute_project_runs(store, pid, cancel_check=lambda: True)
    result = execution.execute_project_runs(store, pid)
    assert (result.total_runs, result.successful, result.failed) == (2, 1, 0)
    assert [run.status for run in result.runs] == ['completed', 'skipped']
    assert not result.failure_ids
    assert updates['last_execution_status'] == 'completed'
