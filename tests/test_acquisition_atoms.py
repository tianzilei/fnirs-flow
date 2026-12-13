"""Scientific invariants and executable port routing for acquisition atoms."""

import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest

from fnirs_flow.acquisition.geometry import build_geometry, pathlength_factors, read_digitize
from fnirs_flow.acquisition.signals import OpticalSignal, dark_correct, native_hb, select, validity
from fnirs_flow.execution.operation_contracts import canonical_operation


@pytest.fixture
def signal():
    channels = [{"channel_id": i + 1, "source_id": "T1", "detector_id": f"R{i + 1}"} for i in range(2)]
    coefficients = np.array([-1.4887, 0.5970, 1.4847, 1.8545, -0.2394, -1.0947], dtype="f4").astype("f8")
    header = {
        "File Information": {"Version": 11.0},
        "Measure Condition": {
            "Hb Expression": 0,
            "Expression 1": {f"k{i + 1}": value for i, value in enumerate(coefficients)},
            "Logical Channel": {
                "values": [{"Transmit": 1, "Recieve": i + 1, "Distance Coefficient": 1.0} for i in range(2)]
            },
        },
        "Channel Order Table": {"Logical Channel": {"values": [1, 2]}},
        "Control Information": {"Fiber Pair": 1},
    }
    data = np.arange(60, dtype="i2").reshape(10, 2, 3) + 100
    return OpticalSignal(
        data,
        np.arange(10) * 0.051,
        channels,
        np.array([780.0, 805.0, 830.0]),
        dark=np.full((10, 2), 10, dtype="i2"),
        flags=np.array([10] + [0] * 9, dtype="u2"),
        marks=np.zeros(10, dtype="i2"),
        errors=np.zeros(10, dtype="i2"),
        header=header,
        metadata={"source_sha256": "synthetic", "history": ["omm_reader"], "events": []},
    )


def test_dark_subtraction_does_not_wrap_or_repeat(signal):
    original = signal.data.copy()
    signal.data[0, 0, 0] = -32768
    signal.dark[0, 0] = 32767
    corrected = dark_correct(signal)
    assert corrected.data[0, 0, 0] == -65535
    assert corrected.data.dtype == np.dtype("i4")
    with pytest.raises(ValueError, match="DARK_ALREADY_APPLIED"):
        dark_correct(corrected)
    assert np.array_equal(signal.data[1:], original[1:])


def test_validity_and_pair_selection_preserve_time_and_ids(signal):
    corrected = dark_correct(signal)
    corrected.data[3, 1, 0] = 0
    check = validity(corrected)
    assert check["keep_pairs"] == [True, False]
    chosen = select(corrected, report=check)
    np.testing.assert_array_equal(chosen.time, signal.time)
    np.testing.assert_array_equal(chosen.data, corrected.data[:, :1])
    assert chosen.channels == signal.channels[:1]
    with pytest.raises(ValueError, match="MASK_INPUT_MISMATCH"):
        select(replace(corrected, metadata={"source_sha256": "other"}), report=check)
    with pytest.raises(ValueError, match="SELECTION_EMPTY"):
        select(corrected, exclude_channels=[1, 2])


def test_validity_serializes_missing_wavelength_and_rejects_concentrations(signal):
    corrected = dark_correct(signal)
    monochromator_failure = corrected.data.astype(float)
    monochromator_failure[:, 1, 0] = np.nan
    result = validity(replace(corrected, data=monochromator_failure))
    assert result["minimum"][1][0] is None and not result["keep_pairs"][1]
    json.dumps(result, allow_nan=False)
    with pytest.raises(ValueError, match="INTENSITY_REQUIRED"):
        validity(native_hb(corrected))


def test_native_contract_retains_pathlength_and_rejects_processed_input(signal):
    hb = native_hb(dark_correct(signal))
    np.testing.assert_array_equal(hb.data[0], 0)
    assert hb.unit == "mM cm" and hb.metadata["quantity"] == "delta_concentration_pathlength"
    with pytest.raises(ValueError, match="NATIVE_PROFILE_INPUT"):
        native_hb(select(dark_correct(signal), include_channels=[1]))
    with pytest.raises(ValueError, match="NATIVE_PROFILE_RECORDS"):
        native_hb(replace(dark_correct(signal), flags=np.array([10, 10] + [0] * 8)))


def test_pos_units_reference_roles_and_duplicate_optodes(tmp_path, signal):
    path = tmp_path / "head.pos"
    path.write_text("3\n1 T1 0 0 0\n2 R1 3 0 0\n3 R2 0 3 0\nNasion 1 2 3\nNasion 1 2 5\nHPI-N 9 9 9\n")
    points = read_digitize(path, source_frame="brainstorm_scs")
    geometry = build_geometry(signal.channels, points, distance_source="digitized", fiducial_convention="anatomical")
    assert [c["distance_mm"] for c in geometry["channels"]] == [30.0, 30.0]
    np.testing.assert_array_equal(geometry["channels"][0]["xyz_mm"], [15, 0, 0])
    np.testing.assert_array_equal(geometry["references"]["Nz"]["xyz_mm"], [10, 20, 40])
    assert "HPI-N" not in geometry["references"]
    points["points"].append(points["points"][0])
    with pytest.raises(ValueError, match="DUPLICATE_OPTODE"):
        build_geometry(signal.channels, points, distance_source="digitized")
    with pytest.raises(ValueError, match="UNIT_CONFLICT"):
        read_digitize(path, source_unit="mm")


def test_no_inferred_distance_or_path_factor(signal):
    with pytest.raises(ValueError, match="DISTANCE_REQUIRED"):
        build_geometry(signal.channels)
    with pytest.raises(ValueError, match="SOURCE_REQUIRED"):
        pathlength_factors(signal.wavelengths, values=[6])
    with pytest.raises(ValueError, match="MODEL_APPLICABILITY"):
        pathlength_factors(signal.wavelengths, mode="scholkmann_wolf_frontal", region="frontal", source="study")
    result = pathlength_factors(
        signal.wavelengths, mode="scholkmann_wolf_frontal", region="frontal", source="study", age_years=20
    )
    np.testing.assert_allclose(result["values"], [5.938050, 5.748696, 5.387960], atol=1e-6)


def test_nfri_insufficient_references(signal):
    from fnirs_flow.acquisition.registration import register_nfri

    geometry = build_geometry(signal.channels, distance_mm=30)
    geometry["source_frame"] = "brainstorm_scs"
    geometry["references"] = {
        key: {"xyz_mm": pos} for key, pos in {"Nz": [0, 100, 0], "AL": [-70, 0, 0], "AR": [70, 0, 0]}.items()
    }
    with pytest.raises(ValueError, match="REFERENCE_COUNT"):
        register_nfri(geometry, "unused")


def test_named_fan_in_rejects_ambiguous_values():
    from fnirs_flow.execution.acquisition_handlers import edge_inputs

    edges = [
        {"source": source, "target": "target", "source_handle": "value", "target_handle": "signal"}
        for source in ["a", "b"]
    ]
    with pytest.raises(ValueError, match="INPUT_AMBIGUOUS"):
        edge_inputs("target", edges, {"a": {"value": 1}, "b": {"value": 2}})
    edge = {"source": "a", "target": "target", "source_handle": "result", "target_handle": "model"}
    assert edge_inputs("target", [edge], {"a": {"beta": 1}}) == {"model": {"beta": 1}}
    with pytest.raises(ValueError, match="OUTPUT_UNAVAILABLE"):
        edge_inputs("target", [edge], {"a": {"signal": 1}}, strict_sources={"a"})


def test_compiled_acquisition_dag_runs_without_loading_mne(tmp_path, monkeypatch, signal):
    from fnirs_flow.acquisition import signals
    from fnirs_flow.adapters.backend_registry import LazyAdapterPool
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    monkeypatch.setattr(signals, "read_omm", lambda *args, **kwargs: signal)
    monkeypatch.setattr(
        LazyAdapterPool, "get", lambda *args, **kwargs: pytest.fail("core atoms loaded a scientific backend")
    )
    library = create_method_atom_library()
    ids = [
        "omm_reader",
        "dark_current_correction",
        "intensity_validity_check",
        "select_channels",
        "write_snirf",
        "shimadzu_native_hb",
        "write_nirs_spm",
    ]
    atoms = [library.create_atom(k, atom_id=k, config_override={"readiness_status": "ready"}) for k in ids]
    next(a for a in atoms if a.id == "select_channels").config["selection_source"] = "validity"
    links = [
        ("omm_reader", "signal", "dark_current_correction", "signal"),
        ("dark_current_correction", "signal", "intensity_validity_check", "signal"),
        ("dark_current_correction", "signal", "select_channels", "signal"),
        ("intensity_validity_check", "validity", "select_channels", "validity"),
        ("select_channels", "signal", "write_snirf", "signal"),
        ("dark_current_correction", "signal", "shimadzu_native_hb", "signal"),
        ("shimadzu_native_hb", "haemoglobin", "write_nirs_spm", "haemoglobin"),
    ]
    flow = FlowGraph(
        flow_id="acquisition",
        name="Acquisition test",
        flow_atoms=atoms,
        edges=[
            FlowEdge(id=f"e{i}", source=s, source_handle=sh, target=t, target_handle=th)
            for i, (s, sh, t, th) in enumerate(links)
        ],
    )
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    dag = compiled.execution_dag.model_dump()
    from fnirs_flow.dependencies.resolver import DependencyResolver

    dependency_plan = DependencyResolver().resolve(dag)
    assert "optical-acquisition-1" in dependency_plan.affected_atoms
    assert all(r.package.distribution not in {"mne", "mne-nirs"} for r in dependency_plan.requirements)
    assert all("target_handle" in edge for edge in dag["edges"])
    source = tmp_path / "input.omm"
    source.write_bytes(b"test")
    result = RunExecutionResult(run_id="test", status="running")
    ExecutionService()._execute_dag(RunContext(run_id="test", data_path=str(source)), dag, tmp_path / "output", result)
    assert result.status == "completed", [(a.atom_id, a.error) for a in result.atom_results]
    assert len(result.atom_results) == len(ids)
    assert all(a.artifacts for a in result.atom_results)
    for atom in result.atom_results:
        for artifact in atom.artifacts:
            file = tmp_path / "output" / artifact["relative_path"]
            assert artifact["atom_id"] == atom.atom_id
            assert hashlib.sha256(file.read_bytes()).hexdigest() == artifact["checksum"]
    assert list((tmp_path / "output").rglob("*.snirf"))
    assert list((tmp_path / "output").rglob("nirs_data.mat"))
    assert not any("ADC" in p.name for p in (tmp_path / "output").rglob("*.json"))


def test_compiled_standard_dag_resolves_geometry_and_pathlength_fan_in(tmp_path, monkeypatch, signal):
    from fnirs_flow.acquisition import signals
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.execution.engine import RunContext
    from fnirs_flow.execution.models import RunExecutionResult
    from fnirs_flow.execution.service import ExecutionService
    from fnirs_flow.flow.models import FlowEdge, FlowGraph
    from fnirs_flow.registry.atom_templates import create_method_atom_library

    monkeypatch.setattr(signals, "read_omm", lambda *a, **kw: signal)
    library = create_method_atom_library()
    ids = [
        "omm_reader",
        "dark_current_correction",
        "intensity_validity_check",
        "select_channels",
        "assign_probe_geometry",
        "resolve_pathlength_factors",
        "optical_density",
        "beer_lambert_law",
        "write_nirs_spm",
    ]
    # Resolve canonical operation templates independently of historical template aliases.
    atoms = []
    for key in ids:
        template = next(t for t in library.all() if canonical_operation(t.operation) == key and not t.backend_binding)
        atoms.append(
            library.create_atom(template.template_id, atom_id=key, config_override={"readiness_status": "ready"})
        )
    by_id = {a.id: a for a in atoms}
    by_id["select_channels"].config["selection_source"] = "validity"
    by_id["assign_probe_geometry"].config["distance_mm"] = 30.0
    by_id["resolve_pathlength_factors"].config.update(values=[6.0], source="synthetic fixture")
    links = [
        ("omm_reader", "signal", "dark_current_correction", "signal"),
        ("dark_current_correction", "signal", "intensity_validity_check", "signal"),
        ("dark_current_correction", "signal", "select_channels", "signal"),
        ("intensity_validity_check", "validity", "select_channels", "validity"),
        ("select_channels", "mapping", "assign_probe_geometry", "mapping"),
        ("omm_reader", "wavelengths", "resolve_pathlength_factors", "wavelengths"),
        ("select_channels", "signal", "optical_density", "raw_data"),
        ("optical_density", "od_data", "beer_lambert_law", "od_data"),
        ("assign_probe_geometry", "geometry", "beer_lambert_law", "geometry"),
        ("resolve_pathlength_factors", "pathlength", "beer_lambert_law", "pathlength"),
        ("beer_lambert_law", "haemoglobin", "write_nirs_spm", "concentration"),
    ]
    flow = FlowGraph(
        flow_id="standard-acquisition",
        name="Standard acquisition test",
        flow_atoms=atoms,
        edges=[
            FlowEdge(id=f"e{i}", source=s, source_handle=sh, target=t, target_handle=th)
            for i, (s, sh, t, th) in enumerate(links)
        ],
    )
    compiled = compile_flow(flow.model_dump(mode="json", by_alias=True, exclude_none=True), tmp_path / "project")
    result = RunExecutionResult(run_id="standard", status="running")
    ExecutionService()._execute_dag(
        RunContext(run_id="standard", data_path="input.omm"),
        compiled.execution_dag.model_dump(),
        tmp_path / "output",
        result,
    )
    assert result.status == "completed", [(a.atom_id, a.error) for a in result.atom_results]
    for atom_id in ("assign_probe_geometry", "resolve_pathlength_factors"):
        node = compiled.execution_dag.atom_map()[atom_id]
        assert node.template_id == atom_id and len(node.template_definition_sha256) == 64
        receipt = next(atom for atom in result.atom_results if atom.atom_id == atom_id)
        assert receipt.artifacts
        for artifact in receipt.artifacts:
            file = tmp_path / "output" / artifact["relative_path"]
            assert hashlib.sha256(file.read_bytes()).hexdigest() == artifact["checksum"]
    metadata = json.loads(next((tmp_path / "output").rglob("hb_metadata.json")).read_text())
    assert metadata["unit"] == "mol/L"
    assert metadata["provenance"]["pathlength"]["source"] == "synthetic fixture"


def test_snirf_roundtrip_preserves_unknown_geometry_and_counts(tmp_path, signal):
    import h5py

    from fnirs_flow.acquisition.exports import write_snirf

    path = tmp_path / "intensity.snirf"
    write_snirf(signal, path)
    with h5py.File(path) as h:
        np.testing.assert_array_equal(h["nirs/data1/dataTimeSeries"][:], signal.data.reshape(10, -1))
        assert np.isnan(h["nirs/probe/sourcePos3D"][:]).all()
        assert h["nirs/metaDataTags/MeasurementTime"].asstr()[()] == "unknown"
        assert json.loads(h["nirs/metaDataTags/OriginalMeasurementMappingJSON"].asstr()[()]) == signal.channels


def test_standard_three_wavelength_conversion_uses_explicit_distances(signal):
    from fnirs_flow.acquisition.exports import hb_from_mne
    from fnirs_flow.acquisition.signals import to_mne
    from fnirs_flow.adapters.mne_nirs_preprocessing import beer_lambert_law, optical_density
    from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
    from fnirs_flow.execution.operation_contracts import OperationContext

    class Adapter:
        to_haemoglobin = staticmethod(beer_lambert_law)

    source = replace(dark_correct(signal), time=signal.time + 12.0)
    raw = to_mne(source)
    od = optical_density(raw)
    geometry = build_geometry(signal.channels, distance_mm=30)
    factors = pathlength_factors(signal.wavelengths, values=[6, 5.8, 5.5], source="synthetic fixture")
    context = OperationContext(Adapter(), od, {"_inputs": {"geometry": geometry, "pathlength": factors}})
    converted = BuiltinOperationHandler._execute_beer_lambert_law(context)
    hb = hb_from_mne(converted)
    assert hb.data.shape == (10, 2, 2)
    assert hb.unit == "mol/L"
    assert hb.metadata["mbll"]["wavelengths_nm"] == [780.0, 805.0, 830.0]
    assert hb.metadata["pathlength"] == factors
    np.testing.assert_array_equal(hb.time, source.time)
    np.testing.assert_allclose(
        od.get_data(),
        -np.log(source.data.reshape(10, -1).T / source.data.reshape(10, -1).T.mean(axis=1, keepdims=True)),
    )
    doubled = BuiltinOperationHandler._execute_beer_lambert_law(
        OperationContext(
            Adapter(),
            od,
            {"_inputs": {"geometry": build_geometry(signal.channels, distance_mm=60), "pathlength": factors}},
        )
    )
    np.testing.assert_allclose(doubled.get_data(), converted.get_data() / 2)
    with pytest.raises(ValueError, match="EXPLICIT_OPTICAL_MODEL_REQUIRED"):
        BuiltinOperationHandler._execute_beer_lambert_law(OperationContext(Adapter(), od, {}))
    assert np.isnan(converted.info["chs"][0]["loc"][:9]).all()


def test_mbll_recovers_known_molar_changes_from_three_wavelength_forward_model(signal):
    from fnirs_flow.acquisition.signals import to_mne
    from fnirs_flow.adapters.mne_nirs_preprocessing import beer_lambert_law

    # OMLC tabulated/interpolated decadic coefficients at 780, 805 and 830 nm.
    spectrum = np.array([[710.0, 1075.44], [840.0, 733.68], [974.0, 693.04]])
    factors = np.array([6.0, 5.8, 5.5])
    distances = [0.03, 0.045]
    ramp = np.linspace(-1, 1, len(signal.time))
    expected = np.array([[ramp * 2e-6, -ramp * 0.7e-6], [-ramp * 1e-6, ramp * 0.3e-6]])
    od = np.stack(
        [
            ((spectrum * 0.2303 * distance * factors[:, None]) @ (concentration * 1e3)).T
            for distance, concentration in zip(distances, expected, strict=True)
        ],
        axis=1,
    )
    raw = to_mne(replace(signal, data=od, dark=None, stage="optical_density", unit="dimensionless"))
    recovered = beer_lambert_law(raw, ppf=factors, sd_distances=np.repeat(distances, 3))
    np.testing.assert_allclose(recovered.get_data(), expected.reshape(4, -1), rtol=1e-13, atol=1e-19)


def test_registration_json_and_native_mat_import_preserve_identity(tmp_path):
    from scipy.io import savemat

    from fnirs_flow.adapters.localization_import import import_projection_coordinate_csv
    from fnirs_flow.adapters.nirsspm_projection import run_nirsspm_surface_projection_csv

    registration = {
        "stage": "mni_cortex",
        "template_id": "synthetic-reference",
        "method": "nfri",
        "channels": [{"channel_id": 42, "cortex_mni_mm": [1, 2, 3], "cortex_sd_mm": [4, 5, 6, 8.8]}],
    }
    path = tmp_path / "registration.json"
    path.write_text(json.dumps({"registration": registration}))
    imported = import_projection_coordinate_csv(path, tmp_path / "json-result")
    row = imported["output"]["rows"][0]
    assert row["channel_id"] == 42 and row["cortex_sd_mm"] == [4, 5, 6, 8.8]
    assert row["coordinate_stage"] == "mni_cortex"
    assert imported["output"]["template_id"] == "synthetic-reference"
    with pytest.raises(ValueError, match="DOUBLE_PROJECTION"):
        run_nirsspm_surface_projection_csv(imported["output"]["artifacts"]["standardized_csv"], tmp_path / "projected")
    mat = tmp_path / "channel.mat"
    savemat(mat, {"preproc_info": {"ch_MNI_mm": np.array([[1], [2], [3], [1]])}})
    with pytest.raises(ValueError, match="MAT_IDENTITY_REQUIRED"):
        import_projection_coordinate_csv(mat, tmp_path / "no-map")
    mapping = tmp_path / "mapping.csv"
    mapping.write_text("row_index,channel_id\n1,42\n")
    native = import_projection_coordinate_csv(
        mat, tmp_path / "mat-result", template_id="synthetic-reference", channel_mapping_path=mapping
    )
    assert native["output"]["rows"][0]["channel_id"] == 42


@pytest.mark.real_data
def test_bundled_nfri_matches_saved_matlab_result():
    import csv
    from pathlib import Path

    from scipy.io import loadmat

    from fnirs_flow.acquisition.geometry import REFERENCES
    from fnirs_flow.acquisition.reference_data import resolve_nirsspm_reference_dir
    from fnirs_flow.acquisition.registration import register_nfri

    root = resolve_nirsspm_reference_dir(Path(__file__).parents[1] / "References/NIRS_SPM_v4_r1")
    sample = root / "Sample_data/Registration"
    if not (sample / "nfri_mni_estimation_origin.csv").exists():
        pytest.skip("optional NIRS-SPM reference data is not distributed")
    with (sample / "nfri_mni_estimation_origin.csv").open() as stream:
        rows = list(csv.reader(stream))[1:]
    refs = {
        REFERENCES[i]: {"xyz_mm": list(map(float, r[1:4]))} for i, r in enumerate(rows) if len(r) == 4 and all(r[1:])
    }
    with (sample / "nfri_mni_estimation_others.csv").open() as stream:
        others = list(csv.reader(stream))
        channels = [
            {"channel_id": int(r[0][2:]), "xyz_mm": list(map(float, r[1:]))} for r in others if r[0].startswith("CH")
        ]
        optodes = {r[0]: list(map(float, r[1:])) for r in others if not r[0].startswith("CH")}
    result = register_nfri(
        {"stage": "subject", "source_frame": "device", "references": refs, "channels": channels, "optodes": optodes},
        root,
    )
    saved = loadmat(sample / "channel_nfri_mni_estimation_sample.mat", simplify_cells=True)
    np.testing.assert_array_equal(
        [r["cortex_mni_mm"] for r in result["channels"]], saved["preproc_info"]["ch_MNI_mm"][:3].T
    )
    assert result["stage"] == "mni_cortex" and len(result["reference_sha256"]) == 20
    assert set(result["optodes"]) == set(optodes)
    assert len(result["subject_to_reference_matrices"]) == 17
    for label, point in result["optodes"].items():
        assert point["subject_mm"] == optodes[label]
        assert len(point["cortex_sd_mm"]) == 4


def test_omm_discovery_includes_raw_runs_and_sidecars(tmp_path):
    from fnirs_flow.data.discovery import discover_dataset

    root = tmp_path / "input"
    root.mkdir()
    (root / "sub-01_task-test_run-1.OMM").write_bytes(b"raw")
    (root / "sub-01_task-test_run-1.ext").write_bytes(b"sidecar")
    (root / "._hidden.OMM").write_bytes(b"metadata")
    manifest = discover_dataset("fixture", tmp_path / "project", local_root=root)
    assert len(manifest.subject_session_runs) == 1
    run = manifest.subject_session_runs[0]
    assert (run.subject, run.task, run.run, run.source_file_role) == ("01", "test", "1", "raw_omm")
    assert sorted(f.role for f in manifest.files) == ["raw_omm", "vendor_sidecar"]


@pytest.mark.real_data
def test_local_omm_native_hb_exactly_matches_official_exports():
    from pathlib import Path

    from fnirs_flow.acquisition.signals import read_omm

    root = Path(__file__).parents[1] / "References/atom_design_sources/2026-10-19/downloads"
    sources = sorted(p for p in root.rglob("*") if p.suffix.lower() == ".omm" and not p.name.startswith("._"))
    if not sources:
        pytest.skip("optional acquisition references are not distributed")
    compared = 0
    for source in sources:
        raw = read_omm(source)
        assert all(c.get("map_id", "").startswith("Map") for c in raw.channels)
        assert raw.data.shape[2] == 3
        peers = [
            p
            for p in source.parent.iterdir()
            if p.stem == source.stem and p.suffix.lower() == ".txt" and not p.name.startswith("._")
        ]
        if not peers:
            continue
        reference = np.loadtxt(
            peers[0], skiprows=35, encoding="utf-8", converters={2: lambda text: float(text.replace("Z", ""))}
        )
        native = native_hb(dark_correct(raw))
        np.testing.assert_array_equal(native.data.reshape(len(native.time), -1), reference[:, 4:])
        compared += 1
    assert compared >= 2


def test_spm_export_decodes_marker_bit_independently_of_other_flags(tmp_path, signal):
    from scipy.io import loadmat

    from fnirs_flow.acquisition._omm.omm_to_nirs_spm import MARKER_FLAG_BIT
    from fnirs_flow.acquisition.exports import write_nirs_spm

    flags = np.array([10, 0x140, 0x240, 0x340, 0x440, 0x540, 0, 0, 0, 0], dtype="u2")
    hb = native_hb(dark_correct(replace(signal, flags=flags)))
    write_nirs_spm(hb, tmp_path, formats=["mat"])
    task = loadmat(tmp_path / "nirs_data.mat")["task"].ravel()
    np.testing.assert_array_equal(task, (flags & MARKER_FLAG_BIT) != 0)
