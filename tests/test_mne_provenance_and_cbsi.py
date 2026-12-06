"""CBSI and raw-provenance regressions for MNE adapters.

These tests deliberately use small stand-ins for MNE Raw objects: the lazy
backend tests reload the mne package, and constructing a real RawArray after
that reload mixes Info classes from two module instances and fails.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from fnirs_flow.adapters.mne_nirs_adapter import _compute_raw_hash, _copy_raw_with_data
from fnirs_flow.adapters.mne_nirs_preprocessing import cbsi_motion_correction


class _Signal:
    def __init__(self, data: np.ndarray) -> None:
        self._data = data
        self.ch_names = [f"ch{index}" for index in range(data.shape[0])]
        self.times = np.arange(data.shape[1], dtype=float) / 10.0

    def get_data(self) -> np.ndarray:
        return self._data


def test_raw_hash_covers_the_whole_signal():
    data = np.arange(12, dtype=float).reshape(2, 6)
    changed = data.copy()
    changed[0, 3] += 1.0

    baseline = _compute_raw_hash(_Signal(data))
    assert baseline == _compute_raw_hash(_Signal(data.copy()))
    assert baseline != _compute_raw_hash(_Signal(changed))
    assert len(baseline) == 64


def test_copy_raw_preserves_annotations_and_acquisition(monkeypatch):
    import mne

    captured: dict[str, object] = {}

    class _FakeRaw:
        def __init__(self, data, info, first_samp=0, verbose=False):
            captured["data"] = data
            captured["info"] = info
            self.annotations = None

        def set_annotations(self, annotations):
            self.annotations = annotations

    monkeypatch.setattr(mne.io, "RawArray", _FakeRaw)
    annotations = {1: {"description": "stim"}}
    acquisition = {"ppf": 6.5, "wavelengths": [760.0, 850.0]}
    source = SimpleNamespace(
        info=SimpleNamespace(copy=lambda: {}),
        first_samp=0,
        annotations=annotations,
        _fnirs_flow_acquisition=acquisition,
    )

    copied = _copy_raw_with_data(source, np.ones((2, 20)))

    assert copied.annotations == annotations
    assert getattr(copied, "_fnirs_flow_acquisition") == acquisition


def test_cbsi_restores_the_functional_component_into_hbo():
    rng = np.random.default_rng(0)
    functional = rng.normal(size=400)
    hbo = functional + 0.05 * rng.normal(size=400)
    hbr = -0.8 * functional + 0.05 * rng.normal(size=400)

    corrected_hbo, corrected_hbr = cbsi_motion_correction(hbo[None, :], hbr[None, :])

    assert np.corrcoef(corrected_hbo[0], functional)[0, 1] > 0.95
    assert np.allclose(corrected_hbr[0], -corrected_hbo[0] / (np.std(hbo) / np.std(hbr)), atol=1e-8)
