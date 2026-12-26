"""Cross-check the actual samples and fitted transformations used after QC."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.processed_hb import ml
from fnirs_flow.processed_hb import windows as win

WINDOW = {"window_id": "all", "start_s": 0, "end_s": 5}


def traces():
    values = np.arange(10.).reshape(5, 2)
    return {"timestamps_s": np.arange(5.), "hbo": values, "hbr": -values, "channel_names": ["a", "b"]}


@pytest.mark.parametrize("invalid", [
    [], [WINDOW, WINDOW], [dict(WINDOW, end_s=0)], [dict(WINDOW, start_s=np.nan)],
    [dict(WINDOW, window_id=None)], [dict(WINDOW, closure="both")],
    {"closure": "right", "windows": [dict(WINDOW, closure="left")]},
])
def test_frozen_windows_reject_invalid_interval_metadata(invalid):
    with pytest.raises(ValueError):
        win.ingest_frozen_window_set(invalid)


@pytest.mark.parametrize("change", [
    {"hbo": np.zeros((2, 3))}, {"timestamps_s": np.arange(6.)}, {"timestamps_s": np.ones(5)},
    {"timestamps_s": [1, 2, 3, 4, np.inf]}, {"channel_names": ["a"]}, {"channel_names": ["a", "a"]},
    {"hbo": np.eye(5), "hbr": np.eye(5)},
])
def test_incompatible_axes(change):
    with pytest.raises(ValueError):
        win.evaluate_processed_hb_window_qc({**traces(), **change}, WINDOW)


def test_qc_and_features_use_joint_sample_support(tmp_path):
    recording = traces()
    recording["hbo"][1, 0] = np.nan
    recording["hbr"][1, 0] = 1e8
    recording["provenance"] = {"sha256": "record"}
    path = tmp_path / "time.json"
    path.write_text(json.dumps(WINDOW))
    windows = win.ingest_frozen_window_set(path)
    qc = win.evaluate_processed_hb_window_qc(recording, [*windows])
    assert qc[0]["valid_sample_count"] == 4 and qc[0]["input_sha256"] == "record"
    features = win.extract_processed_hb_channel_window_features(recording, qc, windows)
    values = {(row["chromophore"], row["feature_name"]): row["feature_value"]
              for row in features if row["channel_id"] == "a"}
    for chrom, sign in (("hbo", 1), ("hbr", -1)):
        assert values[chrom, "mean"] == pytest.approx(sign * 4.5)
        assert values[chrom, "linear_slope"] == pytest.approx(sign * 2)
        assert values[chrom, "auc_abs_signal"] == pytest.approx(12)


def test_trim_trailing_clock_and_handle_large_time_origin():
    record = traces()
    source = SimpleNamespace(channels=["a", "b"])
    windows = win.ingest_frozen_window_set([dict(WINDOW, start_s=1e15, end_s=1e15 + 5)])
    for matrix in (record["hbo"], record["hbo"].T):
        data = SimpleNamespace(time_s=np.arange(7.) + 1e15, hbo=matrix, hbr=-matrix, source=source)
        qc = win.evaluate_processed_hb_window_qc(data, windows)
        rows = win.extract_processed_hb_channel_window_features(
            data, qc, windows, feature_names=["linear_slope"])
        np.testing.assert_allclose([r["feature_value"] for r in rows], [2, -2, 2, -2])


@pytest.mark.parametrize("invalid", [np.zeros(1), np.zeros((1, 2)), np.zeros((1, 2, 3)), [0, 1, 0, np.nan, 0]])
def test_reject_misaligned_or_nonbinary_masks(invalid):
    windows = win.ingest_frozen_window_set(WINDOW)
    with pytest.raises(ValueError, match="artifact mask"):
        win.evaluate_processed_hb_window_qc(traces(), windows, artifact_mask=invalid)
    with pytest.raises(ValueError, match="artifact mask"):
        win.extract_processed_hb_channel_window_features(traces(), [], windows, artifact_mask=invalid)


def test_mask_layout_and_qc_binding():
    windows = win.ingest_frozen_window_set(WINDOW)
    mask = np.array([0, 1, 0, 0, 0])
    data = traces()
    qc = win.evaluate_processed_hb_window_qc(data, windows, artifact_mask=mask, artifact_mask_sha256="mask")
    for arr in (mask, np.tile(mask, (2, 1)), np.tile(mask, (2, 1)).T):
        assert win.evaluate_processed_hb_window_qc(data, windows, artifact_mask=arr, artifact_mask_sha256="mask") == qc
        rows = win.extract_processed_hb_channel_window_features(
            data, qc, windows, artifact_mask=arr, artifact_mask_sha256="mask", feature_names=["mean"])
        np.testing.assert_allclose([r["feature_value"] for r in rows], [4.5, -4.5, 5.5, -5.5])
    for kwargs in (dict(artifact_mask=mask), dict(artifact_mask_sha256="mask")):
        with pytest.raises(ValueError, match="QC"):
            win.extract_processed_hb_channel_window_features(data, qc, windows, **kwargs)


def test_qc_reasons_and_partial_windows():
    data = traces()
    qc = win.evaluate_processed_hb_window_qc(data, dict(WINDOW, end_s=.2), [{"channel_id": "a"}])
    assert qc[0]["valid_sample_fraction"] == 1
    assert qc[1]["qc_reason_code"] == "CHANNEL_MAPPING_MISSING"
    qc = win.evaluate_processed_hb_window_qc(
        data, WINDOW, artifact_mask=[0, 0, 0, 0, 1], max_artifact_duration_s=.5)
    assert qc[0]["qc_reason_code"] == "ARTIFACT_SEGMENT_TOO_LONG"
    for args in (dict(channel_annotations=[{"channel_id": "a"}] * 2),
                 dict(min_valid_sample_fraction=np.nan), dict(max_artifact_duration_s=-1)):
        with pytest.raises(ValueError):
            win.evaluate_processed_hb_window_qc(data, WINDOW, **args)


def test_feature_record_consistency():
    data, windows = traces(), win.ingest_frozen_window_set(WINDOW)
    qc = win.evaluate_processed_hb_window_qc(data, windows)
    for mutation in ({"channel_id": None}, {"subject_id": "other"}):
        with pytest.raises(ValueError):
            win.extract_processed_hb_channel_window_features(data, [qc[0], {**qc[1], **mutation}], windows)
    for kwargs in (dict(feature_names=["other"]), dict(sd_ddof=2)):
        with pytest.raises(ValueError):
            win.extract_processed_hb_channel_window_features(data, qc, windows, **kwargs)


def test_fold_local_selection_is_unit_invariant_and_replayable():
    x = np.array([[0, 1, 2], [2, 2, 2], [0, 3, 2], [1, 4, 2], [3, 40, 2]], dtype=float)
    train, test = np.arange(4), np.array([4])
    for power in [-600, 0, 600]:
        scaled = np.ldexp(x, power)
        tr, te, params = ml._fit_transform(
            scaled, train, test, feature_selection_k=1, y=scaled[:, 1], target_mask=np.array([1, 1, 1, 0, 0]))
        np.testing.assert_equal(params["feature_selection"]["selected_indices"], [1])
        np.testing.assert_allclose(tr[:, 0], (x[train, 1] - 2.5) / np.sqrt(5 / 3))
        np.testing.assert_allclose(ml._apply_transform(scaled[test], params), te)
    tr, _, params = ml._fit_transform(np.full_like(x, np.nan), train, test, pca_variance=.95, feature_selection_k=1)
    np.testing.assert_equal(tr, np.zeros((4, 1)))
    assert params["feature_selection"]["scores"][0] == 0.
    base = {k: params[k] for k in ("median", "mean", "scale")}
    np.testing.assert_equal(ml._apply_transform(x, base), x)
    for changed in (dict(scale=np.zeros(3)), dict(mean=np.zeros(1))):
        with pytest.raises(ValueError):
            ml._apply_transform(x, {**base, **changed})


@pytest.mark.parametrize("options", [
    dict(feature_selection_k=0), dict(feature_selection_k=1.5), dict(modality_groups=["a"]),
    dict(pca_variance=0), dict(pca_components=-1), dict(pca_components=1.5),
])
def test_fold_contract(options):
    with pytest.raises(ValueError):
        ml._fit_transform(np.eye(4), np.arange(3), np.array([3]), **options)


def test_single_target_mask_never_broadcasts_into_neighbor_rows():
    x = np.arange(10.)[:, None]
    y = 2 * x[:, 0] - 4
    mask = np.arange(10) < 8
    y[~mask] = 1e9
    result = ml.nested_grouped_regression(x, y, np.repeat(np.arange(5), 2), alphas=[0], target_mask=mask)
    np.testing.assert_allclose(result["predictions"][:, 0], 2 * x[:, 0] - 4, atol=1e-12)
    assert result["subject_weighted_mae"] < 1e-12
    design = np.c_[np.ones(10), x]
    np.testing.assert_allclose(ml._ridge_fit(design, 2 * x[:, 0] - 4, 0)[:, 0], [-4, 2])
    with pytest.raises(ValueError, match="finite training labels"):
        ml._ridge_fit(design, np.full(10, np.nan), 1)
    for options in (dict(target_mask=[1]), dict(target_mask=[np.nan] * 10), dict(alphas=[-1]),
                    dict(inner_folds=1)):
        with pytest.raises(ValueError):
            ml.nested_grouped_regression(x, y, np.arange(10), **options)
    with pytest.raises(ValueError, match="dimensions"):
        ml.nested_grouped_regression(x, y[:3], np.arange(10))
    with pytest.raises(ValueError, match="at least two"):
        ml.nested_grouped_regression(x, y, np.ones(10))


def test_unavailable_columns_cannot_enter_regression():
    for columns, options in [(["ok"], {"prediction_time": np.inf}), ([5], {}), (["VAS_1"], {"task": "m3"})]:
        with pytest.raises(ValueError):
            ml.validate_information_boundary(columns, **options)
    _, _, params = ml._fit_transform(np.eye(3), np.arange(2), np.array([2]), feature_selection_k=1,
                                     y=np.array([1., np.nan, 1.]))
    np.testing.assert_equal(params["feature_selection"]["scores"], np.zeros(3))
