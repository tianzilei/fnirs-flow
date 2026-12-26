"""Signal transformations must preserve physical units and observation identity."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import scientific_signal_handlers as ops
from fnirs_flow.execution.builtin_handlers import BuiltinOperationHandler
from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.scientific_inputs import ScientificInputs


def call(name, raw=None, **params):
    return ScientificInputs(name, OperationContext(None, raw, params), raw, params, {})


@pytest.mark.parametrize("power", [600, -600, 0])
def test_row_conversion_neither_cycles_nor_clips_coefficients(power):
    scale = 2.**power
    data = np.array([[scale, -scale], [2., 0.]])
    request = call("mbll_conversion", data, pathlength_cm=[scale, 2.], extinction_coefficients=[scale, .5])
    for result in (ops.convert_mbll(request), BuiltinOperationHandler._execute_beer_lambert_law(request.context)):
        np.testing.assert_equal(result, [[1 / scale, -1 / scale], [2., 0.]])


@pytest.mark.parametrize("path,coeff", [
    (0., [1, 2]), (1., [2]), (np.inf, [2, 3]), ([2, 1], [-1, 1]), ([1], [1, 2]),
    (2., [[2, 1]]), (1e-300, [1e-300, 1]), (1e300, [1e300, 1]),
])
def test_invalid_row_conversions(path, coeff):
    request = call("mbll_conversion", np.ones((2, 4)), pathlength_cm=path, extinction_coefficients=coeff)
    with pytest.raises(ValueError):
        ops.convert_mbll(request)
    with pytest.raises(ValueError):
        BuiltinOperationHandler._execute_beer_lambert_law(request.context)


@pytest.mark.parametrize("power", [-600, 0, 600])
def test_mixed_unit_corrections(power):
    a, b, c = np.array([[1, 1, -1, -1], [1, -1, 1, -1], [1, -1, -1, 1]], dtype=float)
    matrix = np.ldexp([a, b], [[power], [-power]])
    data = (7 + 2 * a + b + 4 * c)[None, :]
    residual = ops.regress_nuisance(call("nuisance_regression", data, nuisance=matrix))
    np.testing.assert_allclose(residual, [4 * c], atol=1e-13)
    result = ops.correct_signal(call("cbsi", matrix, chromophores=["hbo", "hbr"]))
    np.testing.assert_allclose(np.ldexp(result, [[-power], [power]]), [(a - b) / 2, (b - a) / 2])


@pytest.mark.parametrize("power", [-600, 0, 600])
def test_power_fraction_and_zscores(power):
    data = np.sin(2 * np.pi * np.arange(128) / 16)[None, :]
    result = ops.detrend_or_spectrum(call("alff", np.ldexp(data, power), sfreq=1., fmin=.06, fmax=.065))
    np.testing.assert_allclose(result["falff"], [1.])
    np.testing.assert_allclose(np.ldexp(result["alff"], -power), [np.sqrt(.5)])
    signal = np.ldexp(np.array([[0.] * 11 + [10.], [.1] * 12]), power)
    mask = ops.detect_artifacts(call("artifacts", signal, threshold=2))["artifact_mask"]
    np.testing.assert_equal(mask, [[False] * 11 + [True], [True] * 12])
    rejection = ops.correct_signal(call("block_rejection", signal, blocks=[[0, 6], [6, 12]], threshold=2))
    assert rejection["keep_mask"] == [True, False]


def test_annotation_times_and_complete_code_mapping():
    annotations = SimpleNamespace(onset=[4., 6.], duration=[.5, 1.], description=["BAD signal", "A"])
    raw = SimpleNamespace(annotations=annotations, first_time=2.)
    result = ops.extract_events(call("events", raw, event_id_mapping={"A": 7}))
    assert result == [dict(onset=4., duration=1., trial_type="A", event_id=7)]
    annotations.description[1] = "edge boundary"
    with pytest.raises(ValueError, match="annotations"):
        ops.extract_events(call("events", raw))
    for table in (None, [dict(onset=1)], [dict(onset=1, duration=-1)], [dict(onset=1, duration=2)]):
        with pytest.raises(ValueError):
            ops.extract_events(call("events", table, event_id_mapping={"A": 1}))


def test_bids_paths_and_native_reader_validation(tmp_path):
    path = tmp_path / "sub-01_nirs.snirf"
    path.touch()
    req = call("bids_import", SimpleNamespace(filenames=[None, path]), _project_dir=tmp_path)
    with pytest.raises(ValueError, match="description"):
        ops.bids_import(req)
    (tmp_path / "dataset_description.json").write_text("{}")
    with pytest.raises(ValueError, match="Name"):
        ops.bids_import(req)
    with pytest.raises(ValueError, match="one BIDS"):
        ops.bids_import(call("bids_import", _project_dir=tmp_path))
    with pytest.raises(ValueError, match="SNIRF"):
        ops.bids_import(call("bids_import", _project_dir=tmp_path, filepath="missing.txt"))
    with pytest.raises(ValueError, match="filepath"):
        ops.import_recording(call("import"))
    assert ops.import_recording(call("import", path)) == path
    assert ops.import_recording(call("import", path=path)) == path
    for name, params in [("iss_reader", {}), ("kernel_reader", {"path": path, "data_type": "other"}),
                         ("iss_reader", {"path": path, "data_type": "other"})]:
        with pytest.raises(ValueError):
            ops.read_native_recording(call(name, **params))


@pytest.mark.parametrize("op,options", [
    ("cbsi", {}), ("cbsi", dict(chromophores=["hbo", "hbr"])),
    ("spline_motion_correction", {"method": "other"}), ("spline_motion_correction", {}),
    ("adaptive", {}), ("adaptive", dict(reference=[1, 2])),
    ("adaptive", dict(reference=np.arange(12), forgetting_factor=0)),
])
def test_correction_requires_aligned_inputs(op, options):
    with pytest.raises(ValueError):
        ops.correct_signal(call(op, np.full((2, 12), .1), **options))


def test_reject_mixed_optodes_and_invalid_recordings():
    raw = SimpleNamespace(ch_names=["S1_D1 hbo", "S2_D2 hbr"], get_data=lambda: np.arange(24.).reshape(2, 12),
                          get_channel_types=lambda: ["hbo", "hbr"])
    with pytest.raises(ValueError, match="optode"):
        ops.correct_signal(call("cbsi", raw))
    with pytest.raises(ValueError, match="optical density"):
        ops.correct_mara(call("mara", raw))
    for function, req in [
        (ops.correct_signal, call("spline_motion_correction", [1.])),
        (ops.correct_signal, call("cbsi", np.ones((3, 4)))),
        (ops.regress_nuisance, call("regression", np.eye(5))),
        (ops.regress_nuisance, call("regression", np.eye(5), nuisance=np.ones(5))),
        (ops.regress_nuisance, call("regression", np.eye(5), nuisance=np.empty((0, 5)))),
        (ops.convert_mbll, call("mbll", [1, 2])),
        (ops.spectral_peak, call("peak", [1.])),
        (ops.detrend_or_spectrum, call("alff", [1.])),
        (ops.detect_artifacts, call("detect", np.ones((1, 2)))),
        (ops.separate_signal, call("separate", np.eye(3), method="other")),
    ]:
        with pytest.raises(ValueError):
            function(req)


def test_component_count_and_ica_algorithm():
    pytest.importorskip("sklearn")
    for data, options in [(np.eye(3), dict(n_components=3)), ([1], {}), (np.eye(3), dict(algorithm="other"))]:
        with pytest.raises(ValueError):
            ops.denoise_components(call("ica", data, **{"n_components": 1, **options}))


def test_strata_require_physical_pairs_and_finite_thresholds():
    qc = dict(channel_names=["S1_D1 760"], sci_values=[.7])
    geometry = {"channels": [dict(source_id="S1", detector_id="D1", distance_mm=5)]}
    opts = dict(channel_qc=qc, geometry=geometry, sci_threshold=.6, short_channel_max_mm=10)
    for change in (dict(geometry=None), dict(sci_threshold=2), dict(short_channel_max_mm=0),
                   dict(channel_qc={}), dict(channel_qc={**qc, "sci_values": [2.]}),
                   dict(geometry={"channels": [dict(channel_id="X", distance_mm=-5)]})):
        with pytest.raises(ValueError):
            ops.stratified_channel_qc(call("qc", **{**opts, **change}))
