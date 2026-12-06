"""CBSI and raw-provenance regressions for MNE adapters."""

from __future__ import annotations

import numpy as np
import pytest

from fnirs_flow.adapters.mne_nirs_adapter import _compute_raw_hash, _copy_raw_with_data
from fnirs_flow.adapters.mne_nirs_preprocessing import cbsi_motion_correction

mne = pytest.importorskip("mne")


def _raw(values: np.ndarray):
    info = mne.create_info(ch_names=[f"ch{i}" for i in range(values.shape[0])], sfreq=10.0, ch_types="hbo")
    return mne.io.RawArray(values, info, verbose=False)


def test_raw_hash_covers_the_whole_signal():
    data = np.arange(12, dtype=float).reshape(2, 6)
    raw = _raw(data)
    changed = data.copy()
    changed[0, 3] += 1.0

    baseline = _compute_raw_hash(raw)
    assert baseline == _compute_raw_hash(_raw(data.copy()))
    assert baseline != _compute_raw_hash(_raw(changed))
    assert len(baseline) == 64


def test_copy_raw_preserves_annotations_and_acquisition():
    raw = _raw(np.ones((2, 20)))
    raw.set_annotations(mne.Annotations(onset=[1.0], duration=[0.0], description=["stim"]))
    acquisition = {"ppf": 6.5, "wavelengths": [760.0, 850.0]}
    setattr(raw, "_fnirs_flow_acquisition", acquisition)

    copied = _copy_raw_with_data(raw, raw.get_data() * 2)

    assert len(copied.annotations) == 1
    assert copied.annotations[0]["description"] == "stim"
    assert getattr(copied, "_fnirs_flow_acquisition") == acquisition


def test_cbsi_restores_the_functional_component_into_hbo():
    rng = np.random.default_rng(0)
    functional = rng.normal(size=400)
    hbo = functional + 0.05 * rng.normal(size=400)
    hbr = -0.8 * functional + 0.05 * rng.normal(size=400)

    corrected_hbo, corrected_hbr = cbsi_motion_correction(hbo[None, :], hbr[None, :])

    assert np.corrcoef(corrected_hbo[0], functional)[0, 1] > 0.95
    assert np.allclose(corrected_hbr[0], -corrected_hbo[0] / (np.std(hbo) / np.std(hbr)), atol=1e-8)
