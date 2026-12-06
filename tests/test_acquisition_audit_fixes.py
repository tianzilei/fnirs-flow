"""Regressions for acquisition identity, record alignment and localization imports."""

import json
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest
from scipy.io import loadmat, savemat

from fnirs_flow.acquisition.exports import hb_from_mne, write_nirs_spm
from fnirs_flow.acquisition.geometry import build_geometry, pathlength_factors
from fnirs_flow.acquisition.signals import OpticalSignal, to_mne
from fnirs_flow.acquisition.spatial import register_mni, write_registration
from fnirs_flow.adapters.localization_import import import_projection_coordinate_csv
from fnirs_flow.adapters.mne_nirs_preprocessing import beer_lambert_law, optical_density
from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
from fnirs_flow.execution.operation_contracts import OperationContext


class Adapter:
    to_haemoglobin = staticmethod(beer_lambert_law)


@pytest.fixture
def signal():
    time = 12 + np.arange(20) * 0.051
    flags = np.zeros(20, dtype="u2")
    flags[0], flags[4] = 10, 320
    return OpticalSignal(
        (100 + np.arange(60)).reshape(20, 1, 3), time,
        [{"channel_id": 42, "source_id": "T1", "detector_id": "R1", "map_id": "Map1"}],
        np.array([780.0, 805.0, 830.0]), stage="dark_corrected",
        flags=flags, marks=np.arange(20, dtype="i2"), errors=np.arange(20, dtype="i2") % 2,
        metadata={
            "source_sha256": "synthetic", "history": ["omm_reader", "dark_current_correction"],
            "event_time_source": "flags",
            "events": [{"onset": float(time[4]), "duration": 0.0, "protocol_type": "recorded_task_flag"}],
        },
    )


def convert(raw, geometry, factors):
    return BuiltinOperationHandler._execute_beer_lambert_law(
        OperationContext(Adapter(), raw, {"_inputs": {"geometry": geometry, "pathlength": factors}})
    )


@pytest.fixture
def optical_model(signal):
    raw = optical_density(to_mne(signal))
    geometry = build_geometry(signal.channels, distance_mm=30)
    factors = pathlength_factors(signal.wavelengths, values=[6], source="synthetic fixture")
    return raw, geometry, factors


@pytest.mark.parametrize("key,value", [("source_id", "T99"), ("detector_id", "R99"), ("map_id", "Map2")])
def test_mbll_rejects_geometry_from_another_pair(optical_model, key, value):
    raw, geometry, factors = optical_model
    geometry["channels"][0][key] = value
    geometry["channels"][0]["distance_mm"] = 60
    with pytest.raises(ValueError, match="MBLL_GEOMETRY_IDENTITY_CONFLICT"):
        convert(raw, geometry, factors)


@pytest.mark.parametrize("change,error", [
    ("duplicate", "GEOMETRY_DUPLICATE_ID"), ("missing", "GEOMETRY_CHANNEL_MISSING"),
    ("unit", "GEOMETRY_CONVENTION"), ("stage", "GEOMETRY_CONVENTION"),
])
def test_mbll_requires_unambiguous_subject_geometry(optical_model, change, error):
    raw, geometry, factors = optical_model
    if change == "duplicate":
        geometry["channels"].append(deepcopy(geometry["channels"][0]))
    elif change == "missing":
        geometry["channels"][0]["channel_id"] = 7
    elif change == "unit":
        geometry["unit"] = "m"
    else:
        geometry["stage"] = "mni_cortex"
    with pytest.raises(ValueError, match=error):
        convert(raw, geometry, factors)


def test_mbll_still_uses_explicit_distance_and_ignores_unselected_short_pairs(optical_model):
    raw, geometry, factors = optical_model
    factors["model"] = "scholkmann_wolf_frontal"
    reference = convert(raw, geometry, factors)
    geometry["channels"][0]["distance_mm"] = 60
    geometry["channels"].append({"channel_id": 7, "source_id": "T2", "detector_id": "R2", "distance_mm": 8})
    changed = convert(raw, geometry, factors)
    np.testing.assert_allclose(changed.get_data(), reference.get_data() / 2)


@pytest.mark.parametrize("crop", [False, True])
def test_standard_hb_export_retains_aligned_record_markers(signal, optical_model, tmp_path, crop):
    raw, geometry, factors = optical_model
    start, stop = (2, 15) if crop else (0, len(signal.time))
    if crop:
        raw.crop(tmin=start / raw.info["sfreq"], tmax=(stop - 1) / raw.info["sfreq"])
    original_onsets = raw.annotations.onset.copy()
    converted = convert(raw, geometry, factors)
    np.testing.assert_allclose(converted.annotations.onset, original_onsets)
    hb = hb_from_mne(converted)
    np.testing.assert_array_equal(hb.time, signal.time[start:stop])
    for name in ("flags", "marks", "errors"):
        np.testing.assert_array_equal(getattr(hb, name), getattr(signal, name)[start:stop])
    write_nirs_spm(hb, tmp_path / "export")
    saved = loadmat(tmp_path / "export/nirs_data.mat", simplify_cells=True)
    expected_task = (signal.flags[start:stop] == 320).astype(float)
    np.testing.assert_array_equal(saved["task"], expected_task)
    np.testing.assert_array_equal(saved["record_flags"], signal.flags[start:stop])
    np.testing.assert_array_equal(saved["mark_count"], signal.marks[start:stop])
    np.testing.assert_array_equal(saved["record_errors"], signal.errors[start:stop])
    text = np.loadtxt(tmp_path / "export/nirs_data.txt")
    np.testing.assert_array_equal(text[:, 1], expected_task)
    np.testing.assert_array_equal(text[:, 3], signal.marks[start:stop])
    np.testing.assert_array_equal(text[:, 0], signal.time[start:stop])


@pytest.mark.parametrize("policy", ["ext", "flags", "none"])
def test_mne_annotations_follow_the_explicit_event_source(signal, policy):
    metadata = deepcopy(signal.metadata)
    metadata["event_time_source"] = policy
    if policy == "ext":
        metadata["events"] = [{"onset": float(signal.time[8]), "duration": 0.102, "protocol_type": 2}]
    raw = to_mne(replace(signal, metadata=metadata))
    if policy == "none":
        assert len(raw.annotations) == 0
    else:
        event = metadata["events"][0]
        np.testing.assert_allclose(raw.annotations.onset, [event["onset"] - signal.time[0]])
        np.testing.assert_allclose(raw.annotations.duration, [event["duration"]])
        assert raw.annotations.description.tolist() == [f"protocol_type_{event['protocol_type']}"]
    np.testing.assert_array_equal(raw._fnirs_flow_acquisition["flags"], signal.flags)


def test_export_rejects_stale_record_markers_after_resampling(optical_model):
    raw, geometry, factors = optical_model
    raw.resample(raw.info["sfreq"] / 2)
    converted = convert(raw, geometry, factors)
    with pytest.raises(ValueError, match="ACQUISITION_SAMPLE_ALIGNMENT"):
        hb_from_mne(converted)


def test_protocol_annotations_cover_only_recorded_samples_without_losing_the_protocol(signal):
    metadata = deepcopy(signal.metadata)
    metadata["event_time_source"] = "ext"
    metadata["events"] = [
        {"onset": float(signal.time[-2]), "duration": 1.0, "protocol_type": 2},
        {"onset": float(signal.time[-1] + 2), "duration": 0.0, "protocol_type": 3},
    ]
    raw = to_mne(replace(signal, metadata=metadata))
    assert len(raw.annotations) == 1
    np.testing.assert_allclose(raw.annotations.duration, [0.102])
    assert raw._fnirs_flow_acquisition["metadata"]["events"] == metadata["events"]


@pytest.mark.parametrize("field", ["flags", "marks", "errors"])
def test_record_vectors_must_match_the_signal_time(signal, field):
    with pytest.raises(ValueError, match="RECORD_ALIGNMENT"):
        replace(signal, **{field: np.zeros(len(signal.time) - 1)})


@pytest.mark.parametrize("unit", ["m", "cm", "", None])
def test_localization_json_rejects_explicit_conflicting_units(tmp_path, unit):
    source = tmp_path / "registration.json"
    source.write_text(json.dumps({
        "stage": "mni_cortex", "unit": unit, "template_id": "template-A",
        "channels": [{"channel_id": 42, "cortex_mni_mm": [0.03, 0.02, 0.05]}],
    }))
    with pytest.raises(ValueError, match="LOCALIZATION_UNIT_CONFLICT"):
        import_projection_coordinate_csv(source, tmp_path / "export")
    assert not (tmp_path / "export").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_localization_json_accepts_mm_and_legacy_missing_units(tmp_path, legacy):
    document = {
        "stage": "mni_cortex", "template_id": "template-A",
        "channels": [{"channel_id": 42, "cortex_mni_mm": [30, 20, 50]}],
    }
    if not legacy:
        document["unit"] = "mm"
    source = tmp_path / "registration.json"
    source.write_text(json.dumps(document))
    result = import_projection_coordinate_csv(source, tmp_path / "export")["output"]
    assert result["rows"][0]["mni_x"] == 30


@pytest.fixture
def saved_registration(tmp_path):
    registration = register_mni(
        [{"channel_id": 42, "xyz_mm": [30, 20, 50]}, {"channel_id": 7, "xyz_mm": [-30, 20, 50]}],
        input_stage="mni_cortex", template_id="template-A",
    )
    write_registration(registration, tmp_path / "registration", formats=["mat"])
    return tmp_path / "registration/registration.mat", tmp_path / "registration/channel_mapping.csv"


@pytest.mark.parametrize("conflict", ["template", "channels"])
def test_mat_import_rejects_overwriting_saved_identity(saved_registration, tmp_path, conflict):
    source, mapping = saved_registration
    template = "template-A"
    if conflict == "template":
        template = "template-B"
    else:
        mapping.write_text("row_index,channel_id\n1,7\n2,42\n")
    with pytest.raises(ValueError, match="LOCALIZATION_IDENTITY_CONFLICT"):
        import_projection_coordinate_csv(
            source, tmp_path / "export", template_id=template, channel_mapping_path=mapping,
        )
    assert not (tmp_path / "export").exists()


def test_mat_import_checks_identity_by_row_index_not_mapping_file_order(saved_registration, tmp_path):
    source, mapping = saved_registration
    mapping.write_text("row_index,channel_id\n2,7\n1,42\n")
    result = import_projection_coordinate_csv(
        source, tmp_path / "export", template_id="template-A", channel_mapping_path=mapping,
    )["output"]
    assert [(row["channel_id"], row["mni_x"]) for row in result["rows"]] == [(7, -30), (42, 30)]


def test_legacy_mat_still_uses_explicit_identity_without_saved_fields(tmp_path):
    source = tmp_path / "legacy.mat"
    savemat(source, {"preproc_info": {"ch_MNI_mm": [[30], [20], [50], [1]]}})
    mapping = tmp_path / "mapping.csv"
    mapping.write_text("row_index,channel_id\n1,42\n")
    result = import_projection_coordinate_csv(
        source, tmp_path / "export", template_id="template-A", channel_mapping_path=mapping,
    )["output"]
    assert result["rows"][0]["channel_id"] == 42


def test_mat_source_and_mapping_resolve_against_the_same_base_dir(saved_registration, tmp_path, monkeypatch):
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    (elsewhere / "registration").mkdir()
    (elsewhere / "registration/channel_mapping.csv").write_text("row_index,channel_id\n1,99\n2,98\n")
    monkeypatch.chdir(elsewhere)
    result = import_projection_coordinate_csv(
        "registration/registration.mat", tmp_path / "export", base_dir=tmp_path,
        template_id="template-A", channel_mapping_path="registration/channel_mapping.csv",
    )["output"]
    assert [row["channel_id"] for row in result["rows"]] == [42, 7]


def test_group_executor_resolves_relative_mat_mapping(saved_registration, tmp_path, monkeypatch):
    import hashlib

    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    atom = create_method_atom_library().create_atom(
        "localization_projection_import", atom_id="localize", config_override={
            "path": "registration/registration.mat", "template_id": "template-A",
            "channel_mapping_path": "registration/channel_mapping.csv",
            "readiness_status": "ready",
        },
    )
    flow = FlowGraph(flow_id="localize", flow_atoms=[atom])
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path)
    node = compiled.execution_dag.atom_map()["localize"]
    assert node.template_id == "localization_projection_import" and len(node.template_definition_sha256) == 64
    results = ExecutionService()._execute_group_scope_atoms(compiled.execution_dag.model_dump(), tmp_path)
    assert len(results) == 1 and results[0].status == "completed", results
    assert results[0].output_handles["channels"] == 2
    for artifact in results[0].artifacts:
        file = tmp_path / artifact["relative_path"]
        assert hashlib.sha256(file.read_bytes()).hexdigest() == artifact["checksum"]
