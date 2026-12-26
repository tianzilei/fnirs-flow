"""Real-data contracts for advanced Cedalion MethodAtoms (26.5.1 datasets).

Set FNIRS_CEDALION_REFERENCES=1 to allow Cedalion's hash-checked downloads.
"""

# ruff: noqa: E402
import json
import math
import os

import numpy as np
import pytest

cd = pytest.importorskip("cedalion.data")
from cedalion import units
from cedalion.models.glm.basis_functions import Gamma
from cedalion.models.glm.design_matrix import drift_regressors, hrf_regressors

from fnirs_flow.adapters.cedalion_adapter import CedalionAdapter
from fnirs_flow.execution.artifact_writer import _scientific_json_value
from fnirs_flow.execution.operations import OperationContext, create_default_registry

# Keep upstream diagnostics visible. Accelerate on macOS can set floating-point
# flags in finite GEMM results, so the reference checks below also require finite JSON.
pytestmark = [
    pytest.mark.filterwarnings("default:.*encountered in matmul:RuntimeWarning"),
    pytest.mark.filterwarnings("default:Bitwise inversion.*:DeprecationWarning:cedalion"),
    pytest.mark.filterwarnings("default:voxel size is not 1 mm:UserWarning:cedalion"),
    pytest.mark.cedalion,
    pytest.mark.skipif(
        os.getenv("FNIRS_CEDALION_REFERENCES") != "1", reason="Requires the Cedalion reference datasets"
    ),
]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    from fnirs_flow.compiler.compiler import compile_flow
    from fnirs_flow.flow.models import FlowGraph
    from fnirs_flow.registry.atom_templates import ALL_METHOD_ATOM_TEMPLATES, create_method_atom_library

    adapter = CedalionAdapter()
    library = create_method_atom_library()
    plans = {}
    registry = create_default_registry()

    def execute(operation, packet, **config):
        if operation not in plans:
            template = next(t for t in ALL_METHOD_ATOM_TEMPLATES if t.operation == operation)
            atom = library.create_atom(template.template_id, atom_id="target")
            graph = FlowGraph(flow_id="verify-cedalion", flow_atoms=[atom])
            plan = compile_flow(graph.model_dump(mode="json", by_alias=True, exclude_none=True),
                                tmp_path_factory.mktemp(operation))
            plans[operation] = plan.execution_dag.atom_map()["target"]
        node = plans[operation]
        assert node.backend_id == "cedalion"
        ctx = OperationContext(adapter, None, {**node.parameters, "_inputs": {"input_data": packet}, **config})
        value = registry.execute(operation, ctx)
        assert value is not None
        assert json.dumps(_scientific_json_value(value), allow_nan=False)
        return value

    return execute


@pytest.fixture(scope="module")
def rec():
    adapter = CedalionAdapter()
    return adapter.to_haemoglobin(adapter.to_optical_density(cd.get_fingertapping()))


@pytest.fixture(scope="module")
def head(run):
    # Keep the hash-pinned 3 mm reference grid. The current atlas helper
    # selects a different grid and would no longer exercise volume scaling.
    from pathlib import Path

    import pooch

    paths = cd.DATASETS.fetch("colin27_segmentation_downsampled_3x3x3.zip", processor=pooch.Unzip())
    landmarks = "landmarks.mrk.json"
    directory, = [Path(p).parent for p in paths if Path(p).name == landmarks]
    files = {
        "csf": "mask_csf.nii", "gm": "mask_gray.nii", "scalp": "mask_skin.nii",
        "skull": "mask_bone.nii", "wm": "mask_white.nii",
    }
    return run(
        "head_model_construction",
        str(directory),
        mask_files=files,
        landmarks_file=landmarks,
        brain_face_count=None,
        scalp_face_count=None,
    )


def test_head_model(run, head, tmp_path):
    assert (head.brain.nvertices, head.scalp.nvertices) == (14347, 16995)
    assert set(head.landmarks.label.values) == {"Nz", "Iz", "LPA", "RPA"}
    assert head.voxel_to_vertex_brain.shape[1] == head.brain.nvertices
    with pytest.raises(RuntimeError):
        run("head_model_construction", str(tmp_path))


@pytest.fixture(scope="module")
def forward(run, head, rec):
    geometry = head.align_and_snap_to_scalp(rec.geo3d, mode="trans_rot_isoscale")
    measurement = rec["amp"].isel(channel=slice(0, 2), time=0).pint.dequantify().to_dataframe(name="amp").reset_index()
    positions = geometry.sel(label=list(dict.fromkeys([*measurement.source, *measurement.detector])))
    return run(
        "forward_model_simulation",
        {"head_model": head, "geo3d": positions, "measurement_list": measurement},
        n_photons=1000000,
        seed=42,
    )


def test_forward(run, forward, head):
    assert forward["sensitivity_matrix"].shape == (2, 31342, 2)
    assert forward["voxel_integral_checked"] is True
    assert forward["voxel_volume_mm3"] == pytest.approx(27.0)
    assert (forward["fluence_per_channel"] > 0).all()
    with pytest.raises(RuntimeError, match="n_photons"):
        run("forward_model_simulation", head, geo3d=[], measurement_list=[], n_photons=0)


def test_reconstruction(run, forward, rec):
    from cedalion.dot.image_recon import ImageRecon

    od = rec["od"].isel(channel=slice(0, 2), time=slice(0, 3))
    result = run("image_reconstruction", forward, od_data=od)
    reference = ImageRecon(
        forward["sensitivity_matrix"], recon_mode="conc", alpha_meas=0.001, alpha_spatial=0.01
    ).reconstruct(od)
    assert set(result.chromo.values) == {"HbO", "HbR"}
    assert result.pint.units == units.micromolar
    np.testing.assert_allclose(result.pint.dequantify(), reference.pint.dequantify())
    with pytest.raises(RuntimeError, match="channel"):
        run("image_reconstruction", forward, od_data=od.isel(channel=[1, 0]))


def test_tissue(run, head):
    from cedalion.dot.tissue_properties import get_tissue_properties

    props = run("tissue_properties", head.segmentation_masks, wavelengths=[760, 850])
    np.testing.assert_array_equal(
        props["optical_properties"], get_tissue_properties(head.segmentation_masks, [760, 850])
    )
    assert len(props["tissue_labels"]) == 6
    with pytest.raises(RuntimeError, match="positive"):
        run("tissue_properties", ["gm"], wavelengths=[-1])


def test_photogrammetry(run, head):
    from scipy.spatial import cKDTree

    # Hand-picked mm landmarks from Cedalion tutorial 41, same Einstar scan.
    fiducials = {
        "Nz": [14.0042, -7.8486, 449.7784],
        "Iz": [99.0992, 29.7215, 620.7388],
        "LPA": [82.8771, 79.795, 498.3339],
        "RPA": [15.1721, -60.5619, 563.2962],
    }
    scan = cd.get_photogrammetry_example_scan()[0]
    result = run(
        "photogrammetry_coregistration",
        scan,
        head_model=head,
        scan_crs="digitized",
        scan_unit="mm",
        colors={"O": (0.11, 0.21, 0.7, 1)},
        fiducials_mm=fiducials,
    )
    points = result["optode_positions"]
    assert points.shape == (61, 3)
    assert cKDTree(head.scalp.mesh.vertices).query(points.pint.dequantify().values)[0].max() < 1e-5
    with pytest.raises(RuntimeError, match="scan_unit"):
        run("photogrammetry_coregistration", scan, head_model=head)


@pytest.fixture(scope="module")
def signal(rec):
    return rec["conc"].isel(channel=slice(0, 4), time=slice(0, 2000))


def test_spoc(run, signal):
    from cedalion.sigdecomp.unimodal.spoc import SPoC

    x = signal.sel(chromo="HbO", drop=True)
    target = signal.sel(chromo="HbR", drop=True).isel(channel=0).coarsen(time=50).mean()
    result = run("spoc_decomposition", x, target_signal=target, n_components=2)
    reference = SPoC().fit(x.pint.dequantify(), target.pint.dequantify())
    np.testing.assert_allclose(result["scores"], reference[:2])
    assert result["temporal_components"].shape == (2, 2000)
    with pytest.raises(RuntimeError, match="components"):
        run("spoc_decomposition", x, target_signal=target, n_components=6)


def test_ica(run, signal, fixed_start):
    result = run("ica_signal_decomposition", signal, chromophore="HbO")
    # Reference reconstruction independent of the adapter's array contraction.
    components = result["independent_components"]
    reference = [
        [math.fsum(row * sample) for sample in components.T]
        for row in result["mixing_matrix"]
    ]
    np.testing.assert_allclose(
        reference,
        signal.sel(chromo="HbO").pint.dequantify(),
        atol=1e-12,
    )
    with pytest.raises(ValueError, match="chromophore"):
        run("ica_signal_decomposition", signal)


@pytest.fixture(scope="module")
def spa_recording():
    import xarray as xr

    adapter = CedalionAdapter()
    rec = adapter.to_haemoglobin(adapter.to_optical_density(cd.get_spa_fnirs()))
    x = rec["conc"].isel(channel=slice(0, 4))
    names = ["Resp", "Pleth"]
    channels = []
    for key in names:
        aux = rec.aux_ts[key].pint.dequantify()
        assert aux.time.values[0] <= x.time.values[0] < x.time.values[-1] <= aux.time.values[-1]
        channels.append(np.interp(x.time.values, aux.time.values, aux.values.ravel()))
    return x, xr.DataArray(np.stack(channels), dims=["channel", "time"], coords={"channel": names, "time": x.time})


@pytest.fixture
def fixed_start():
    state = np.random.get_state()
    np.random.seed(7)
    try:
        yield
    finally:
        np.random.set_state(state)


@pytest.mark.parametrize("method", ["tCCA", "MSPoC"])
def test_multimodal(run, spa_recording, method, fixed_start):
    signal, y = spa_recording
    if method == "MSPoC":
        y = y.coarsen(time=10).mean()
    result = run(
        "multimodal_decomposition",
        signal,
        chromophore="HbO",
        auxiliary_data=y,
        method=method,
        n_components=1,
        time_shifts=[0, 1],
        shift_source=False,
    )
    a, b = result["shared_components"]
    assert a.shape == b.shape == (y.sizes["time"], 1)
    np.testing.assert_array_equal(a.time, b.time)
    expected = {"tCCA": .412885028, "MSPoC": .279805872}
    assert abs(result["canonical_correlations"][0]) == pytest.approx(expected[method], abs=1e-5)
    assert np.corrcoef(a.values.ravel(), b.values.ravel())[0, 1] == pytest.approx(result["canonical_correlations"][0])
    with pytest.raises(RuntimeError):
        run("multimodal_decomposition", signal, chromophore="HbO", auxiliary_data=y, method=method, n_components=7)


def test_synthetic_hrf(run, head, signal, rec):
    values = dict(
        seed_vertices=[127],
        timeseries=signal.isel(time=slice(0, 180, 4)),
        basis_functions=Gamma(0 * units.s, 3 * units.s),
        stimulus_df=rec.stim.iloc[:1].assign(onset=2.0),
    )
    result = run("synthetic_hrf_generation", head, **values)
    assert "time" in result["hrf_timecourse"].dims
    assert result["spatial_activation_map"].pint.to("micromolar").pint.dequantify().max().item() == pytest.approx(1)
    with pytest.raises(RuntimeError, match="seed"):
        run("synthetic_hrf_generation", head, **{**values, "seed_vertices": [-1]})


def test_artifacts(run, signal):
    timing = [{"onset": 5.0, "duration": 2.0, "trial_type": "spike", "channel": "S1D1"}]
    original = signal.copy(deep=True)
    result = run("synthetic_artifact_generation", signal, timing=timing, mode="manual")
    assert signal.identical(original)
    assert result["artifact_mask"].sel(channel="S1D1").any()
    assert not result["artifact_mask"].isel(channel=slice(1, None)).any()
    with pytest.raises(ValueError, match="timing"):
        run("synthetic_artifact_generation", signal, timing=[dict(timing[0], onset=-5.0)])


def test_features(run, signal, rec):
    events = rec.stim[rec.stim.onset.between(10, 220)]
    epochs = signal.cd.to_epochs(events, list(events.trial_type.unique()), 2 * units.s, 10 * units.s)
    result = run("epoch_feature_extraction", epochs, feature_types=["mean"], reltime_slices={"mean": [0, 5]})
    assert result.shape == (len(events), 8)
    expected = epochs.sel(reltime=slice(0, 5)).pint.dequantify().mean("reltime").values.reshape(len(events), -1)
    np.testing.assert_allclose(np.sort(result.values), np.sort(expected))
    with pytest.raises(RuntimeError):
        run("epoch_feature_extraction", epochs, feature_types=["unknown"])


@pytest.fixture(scope="module")
def basis(run):
    return run("glm_basis_functions", {"basis_type": "gamma", "tau_s": 0.0, "sigma_s": 3.0})


def test_basis(run, basis, signal):
    assert basis(signal).identical(Gamma(0 * units.s, 3 * units.s)(signal))
    with pytest.raises(RuntimeError, match="positive"):
        run("glm_basis_functions", {"tau_s": 0.0, "sigma_s": -1.0})


@pytest.fixture(scope="module")
def design(run, basis, rec, signal):
    return run("glm_design_matrix_construction", basis, stimulus_df=rec.stim.iloc[:2], timeseries=signal, drift_order=1)


def test_design(run, basis, design, signal, rec):
    reference = hrf_regressors(signal, rec.stim.iloc[:2], basis) & drift_regressors(signal, 1)
    assert design.common.identical(reference.common)
    with pytest.raises(RuntimeError, match="events"):
        run("glm_design_matrix_construction", basis, stimulus_df=[], timeseries=signal)


def test_uncertainty(run, design, signal):
    result = run("glm_fit_with_uncertainty", design, data=signal, confidence_level=0.9)
    model = CedalionAdapter().fit_glm(design, signal, max_jobs=1).values[0, 0]
    np.testing.assert_allclose(result["confidence_intervals"][0, 0], model.conf_int(alpha=0.1))
    np.testing.assert_allclose(
        result["prediction_intervals"][0, 0], model.get_prediction().conf_int(obs=True, alpha=0.1)
    )
    with pytest.raises(ValueError, match="confidence_level"):
        run("glm_fit_with_uncertainty", design, data=signal, confidence_level=1)
