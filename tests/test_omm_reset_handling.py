"""Vendor haemoglobin conversion restarts at each zero-reset record."""

from __future__ import annotations

import numpy as np

from fnirs_flow.acquisition._omm.omm_to_nirs_spm import hb_coefficients, intensity_to_hb


def _coefficients():
    import json
    from pathlib import Path

    schema = json.loads(
        (Path(__file__).resolve().parents[1] / "fnirs_flow/acquisition/_omm/vendor_schema.json").read_text()
    )
    return hb_coefficients(schema)


def _synthetic_adc(levels):
    # one channel, three wavelengths + dark; intensity levels per segment
    adc = np.zeros((len(levels), 1, 4), dtype="i2")
    for index, level in enumerate(levels):
        adc[index, 0, 1:] = level
    return adc


def test_single_reset_matches_first_frame_zeroing():
    coefficients = _coefficients()
    adc = _synthetic_adc([500] * 6)
    plain, _ = intensity_to_hb(adc, coefficients)
    explicit, _ = intensity_to_hb(adc, coefficients, np.array([True] + [False] * 5))
    assert np.array_equal(plain, explicit)


def test_second_reset_restarts_the_segment_baseline():
    coefficients = _coefficients()
    adc = _synthetic_adc([500, 500, 500, 200, 200, 200])
    plain, _ = intensity_to_hb(adc, coefficients)
    reset, _ = intensity_to_hb(adc, coefficients, np.array([True, False, False, True, False, False]))
    # the reset segment starts at zero instead of carrying the step from t0
    assert np.all(reset[3:4] == 0)
    assert np.all(reset[3:] == 0)
    assert not np.allclose(plain[3:], reset[3:])


def test_reset_mask_shape_is_validated():
    coefficients = _coefficients()
    adc = _synthetic_adc([500] * 4)
    try:
        intensity_to_hb(adc, coefficients, np.array([True, False]))
    except ValueError as exc:
        assert "reset_mask" in str(exc)
    else:
        raise AssertionError("expected reset_mask validation")
