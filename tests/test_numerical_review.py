"""Check exact inputs and analytical results at numerical scale boundaries."""

from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.analysis.first_level_solvers import _estimate_rho, _huber_weights
from fnirs_flow.analysis.numerics import design_rank_and_condition, finite_pinv
from fnirs_flow.data.bids_events import parse_event_rows
from fnirs_flow.data.frozen_events import ingest_frozen_events
from fnirs_flow.data.group_analysis import (
    build_group_design_matrix,
    compile_contrast_expression,
    compile_group_contrasts,
)
from fnirs_flow.execution.recording_timeline import _channel_values
from fnirs_flow.execution.task_inputs import parse_task_events
from fnirs_flow.processed_hb.contracts import audit_events


@pytest.mark.parametrize("field", ["onset", "duration"])
@pytest.mark.parametrize("value", ["-1e-999", "1e-999", "1_2"])
def test_event_timing_preserved_or_rejected(field, value):
    row = dict(onset="0", duration="1", trial_type="tap", event_eligible="true")
    row[field] = value
    with pytest.raises(ValueError):
        audit_events([row], first_time_s=0, last_time_s=100)


@pytest.mark.parametrize("field", ["onset", "duration", "sync_uncertainty_s"])
def test_frozen_event_never_rounds_nonzero_timing_to_zero(tmp_path, field):
    row = dict(fnirs_record_id="R", onset="0", duration="1", trial_type="tap", window_id="w", sync_uncertainty_s="0")
    row[field] = "-1e-999"
    path = tmp_path / "events.tsv"
    path.write_text("\t".join(row) + "\n" + "\t".join(row.values()) + "\n")
    with pytest.raises(ValueError):
        ingest_frozen_events(path, "R")


@pytest.mark.parametrize(
    "onset,duration",
    [
        ("-1e-999", "1"),
        ("0", "1e-999"),
        ("0", "-1e-999"),
        ("1_2", "0"),
        ("1e20", "1"),
        ("0", "1e20"),
        ("9223372036854774784", "1024"),
    ],
)
def test_bids_rejects_losses_before_conversion_to_sample_indices(tmp_path, onset, duration):
    path = tmp_path / "events.tsv"
    path.write_text(f"onset\tduration\ttrial_type\n{onset}\t{duration}\ttap\n")
    with pytest.raises(ValueError):
        parse_task_events(str(path), 1.0, strict=True)


def test_bids_keeps_subnormals_and_never_invents_excluded_time():
    audit = []
    rows = [
        dict(onset="1e-999", duration="1", trial_type="tap", include="0"),
        dict(onset="0e-999", duration="5e-324", trial_type="tap", include="1"),
    ]
    samples, ids = parse_event_rows(rows, 10, events_path="events", audit=audit)
    assert ids == {"tap": 1} and samples.tolist() == [[0, 1, 1]]
    assert audit[0].onset_s is None and audit[1].duration_s == 5e-324


def test_bids_duplicate_labels_cannot_renumber_events():
    with pytest.raises(ValueError, match="duplicate"):
        parse_event_rows(
            [dict(onset="0", trial_type="tap")], 10, events_path="events", expected_conditions=["tap", "tap"]
        )


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("0.1*x + 0.2*x - 0.3*x + y", [0, 1]),
        ("10000000000000000*x + x - 10000000000000000*x + y", [1, 1]),
    ],
)
def test_group_coefficient_is_rounded_once_per_column(expression, expected):
    assert compile_contrast_expression(expression, ["x", "y"]) == expected


@pytest.mark.parametrize("expr", ["0.1*x + 0.2*x - 0.3*x", "9" * 320 + "*x", "0." + "0" * 330 + "1*x + y"])
def test_invalid_total_or_unrepresentable_contrast(expr):
    with pytest.raises(ValueError, match="CONTRAST_NOT_ESTIMABLE"):
        compile_contrast_expression(expr, ["x", "y"])


@pytest.mark.parametrize("value", [True, "1e-999", "nan", "1_0", "inf"])
@pytest.mark.parametrize("kind", ["T", "F"])
def test_group_raw_contrast_weights_checked_before_fitting(value, kind):
    spec = dict(weights=[1, value]) if kind == "T" else dict(type="F", weight_matrix=[[1, value]])
    with pytest.raises(ValueError):
        compile_group_contrasts([spec], ["x", "y"])


def test_group_design_cancellation_preserves_covariate_center():
    rows = [dict(participant_id=str(i), x=x) for i, x in enumerate([1e16, 1, -1e16, 0])]
    design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["x"])
    assert design.design_matrix[-1]["x_centered"] == -0.25


@pytest.mark.parametrize("factor", [1e-200, 1e200])
def test_ar_estimate_is_scale_invariant(factor):
    # (2 - 6 - 12) / (1 + 4 + 9) = -8/7, clipped at -0.95.
    assert _estimate_rho(np.array([1.0, 2.0, -3.0, 4.0]) * factor, 0.95) == -0.95
    assert _estimate_rho(np.array([1.0, 2.0, -3.0, -1.0]) * factor, 0.95) == pytest.approx(-1 / 14)


@pytest.mark.parametrize("factor", [1e-200, 1e200])
def test_tied_huber_residuals_have_same_weights_in_all_units(factor):
    weights, scale = _huber_weights(np.array([0.0, 0.0, 0.0, 2.0 * factor]), 1.0)
    assert scale / factor == pytest.approx(1.0)
    np.testing.assert_array_equal(weights, [1.0, 1.0, 1.0, 0.5])


def test_largest_singular_value_need_not_fit_in_float():
    scale = 1.5e308
    signs = np.array([[1.0, 1.0], [1.0, -1.0]])
    matrix = scale * signs
    inverse = finite_pinv(matrix)
    np.testing.assert_allclose(inverse * scale, signs * 0.5, rtol=1e-14, atol=0)
    rank, condition = design_rank_and_condition(matrix)
    assert rank == 2 and condition == pytest.approx(1.0)


@pytest.mark.parametrize(
    "values,expected",
    [
        ([1e16, 1.0, -1e16], 1 / 3),
        ([1e308, 1e308, 1.0, -1e308, -1e308], 0.2),
        ([1e308, 1e308, 1e-100, -1e308, -1e308], 2e-101),
    ],
)
def test_smoothing_preserves_cancellation_inside_window(values, expected):
    data = np.array(values)
    raw = SimpleNamespace(n_times=len(data), get_data=lambda picks, start, stop: data[None, start:stop])
    mid = len(data) // 2
    assert _channel_values(raw, 0, mid, mid + 1, mid)[0] == expected


@pytest.mark.parametrize("values", [[], [np.inf]])
def test_invalid_rms_inputs(values):
    from fnirs_flow.analysis.numerics import root_mean_square

    with pytest.raises(ValueError, match="RMS"):
        root_mean_square(np.asarray(values))


def test_unusable_group_inputs():
    with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE"):
        build_group_design_matrix(
            [dict(participant_id="a", x="nan")], design_type="multiple_regression", covariates=["x"]
        )
    with pytest.raises(ValueError, match="numeric field"):
        compile_group_contrasts([dict(weights=[1, None])], ["x", "y"])


def test_signal_and_contrast_contractions_must_preserve_identity():
    from fnirs_flow.analysis.contrasts import weighted_estimates
    from fnirs_flow.data.processed_hb_models import total_hb_error

    with pytest.raises(ValueError, match="dimensions"):
        weighted_estimates(np.ones((1, 1)), np.ones((1, 2)))
    with pytest.raises(ValueError, match="shape"):
        total_hb_error(np.ones((2, 1)), np.ones((2, 3)), np.ones((2, 3)))


@pytest.mark.parametrize("start,dt,duration,expected", [
    (1e16, 2., 1., [1., 0.]), (1., 1., 1e-20, [1e-20, 0.]), (1e16, 1., 0., [1., 0.]),
])
def test_boxcar_mass_does_not_depend_on_absolute_clock(start, dt, duration, expected):
    from fnirs_flow.analysis.hrf import stimulus_mass

    times = start + np.array([0., 2.])
    np.testing.assert_array_equal(stimulus_mass(times, start, duration, dt), expected)
    assert stimulus_mass(times, times[-1], duration, dt)[-1] == expected[0]


@pytest.mark.parametrize("factor", [1e-200, 1e200])
def test_template_scores_are_independent_of_chromophore_units(factor):
    from fnirs_flow.analysis.hb_stimulus import _cbsi_contrast, _scores

    trace = np.array([[0., 1., 3., 1., 2., 0., 1., 2., 1.]])
    target = trace[0, :6]
    expected = 2 * (trace - trace.mean()) / trace.std()
    np.testing.assert_allclose(_cbsi_contrast(trace * factor, -trace / factor), expected, atol=1e-12)
    assert _scores(trace * factor, target)[0, 0] == pytest.approx(1.)


def test_opposite_extreme_times_are_unmatched_without_overflow():
    from fnirs_flow.analysis.hb_stimulus import match_onsets

    assert match_onsets([1.6e308, 1.7e308], [-1.5e308, 1.6e308], 1e308) == [0.]



def test_covariates_centered_before_rounding_the_baseline():
    offset = float(2**53)
    rows = [dict(participant_id=str(i), age=offset + x) for i, x in enumerate([0., 2., 2., 0.])]
    design = build_group_design_matrix(rows, design_type="multiple_regression", covariates=["age"])
    assert [row["age_centered"] for row in design.design_matrix] == [-1., 1., 1., -1.]


@pytest.mark.parametrize("scale", [1e-200, 1e308])
def test_covariance_admissibility_has_no_unit_floor(scale):
    from fnirs_flow.analysis.first_level_solvers import SolverConfig, _check_covariance

    _check_covariance(np.diag([scale, scale]), SolverConfig())
    with pytest.raises(ValueError, match="COVARIANCE_NOT_PSD"):
        _check_covariance(np.diag([scale, -scale]), SolverConfig())


def test_short_and_large_distances_coexist_in_assignment():
    from fnirs_flow.analysis.hb_stimulus import match_onsets

    assert match_onsets([0.], [1e-200, 1e300], 1e-200) == [1e-200]



def test_overflowing_centered_covariate_is_rejected():
    rows = [dict(participant_id=str(i), age=x) for i, x in enumerate([1.7e308, -1.7e308, -1.7e308])]
    with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE"):
        build_group_design_matrix(rows, design_type="multiple_regression", covariates=["age"])


def test_group_scaling_checks_the_whole_matrix_before_equilibration():
    from fnirs_flow.data.group_analysis import _scaled_design

    matrix = np.array([[1e-200, -1e200], [0.0, 2e200]])
    normalized, scales = _scaled_design(matrix)
    assert np.all((np.abs(normalized).max(axis=0) >= 1) & (np.abs(normalized).max(axis=0) < 2))
    np.testing.assert_array_equal(normalized * scales, matrix)
    matrix[1, 1] = np.inf
    with pytest.raises(ValueError, match="GROUP_GLM_NONFINITE: invalid design matrix"):
        _scaled_design(matrix)
