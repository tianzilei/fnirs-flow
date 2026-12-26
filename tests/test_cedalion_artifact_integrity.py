"""Verify the exact channel support of auto-scaled Cedalion artifacts."""

from importlib import import_module
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.adapters import cedalion_steps as steps

pytestmark = pytest.mark.cedalion
cedalion = pytest.importorskip("cedalion")
xr = pytest.importorskip("xarray")
pd = pytest.importorskip("pandas")


def clean():
    a = np.arange(160.0, dtype=float).reshape(2, 2, 40)
    return xr.DataArray(
        a,
        dims=("channel", "wavelength", "time"),
        coords={"channel": ["C1", "C2"], "wavelength": [760, 850], "time": np.arange(40.0)},
    ).pint.quantify("V")


def table(**kwargs):
    row = dict(onset=8.0, duration=1.0, trial_type="spike", channel="C1")
    return pd.DataFrame([{**row, **kwargs}])


@pytest.mark.parametrize("random", [False, True])
def test_correct_channel_gets_one_spike(random, monkeypatch):
    source = clean()
    options = {}
    if random:

        def events(time, n, types):
            assert n == 1 and types == ["spike"] and len(time) == 40
            return table()

        monkeypatch.setattr(import_module("cedalion.sim.synthetic_artifact"), "random_events_num", events)
    else:
        options["timing"] = table()
    actual = steps.generate_synthetic_artifacts(source, 1, ["spike"], window_size=4, **options)
    delta = (actual - source).pint.dequantify().values
    np.testing.assert_array_equal(delta[1], 0.0)
    # The median peak-to-peak range of four consecutive samples of a ramp is three.
    np.testing.assert_allclose(delta[0, :, 8], 3.0)
    np.testing.assert_allclose(delta[0, :, 9], 3 * np.exp(-0.5))
    np.testing.assert_array_equal(source.pint.dequantify().values, np.arange(160.0).reshape(2, 2, 40))


@pytest.mark.parametrize("kw", [dict(channel="missing"), dict(onset=40.0), dict(channel=[]), dict(duration=0.0)])
def test_auto_fails_on_silently_dropped_stimuli(kw):
    with pytest.raises(RuntimeError, match="channel|timing"):
        steps.generate_synthetic_artifacts(clean(), timing=table(**kw), window_size=4)


def test_auto_artifact_options():
    for kw in [dict(n_artifacts=-1), dict(timing=table(), window_size=1), dict(timing=table(), scale=np.inf)]:
        with pytest.raises(RuntimeError):
            steps.generate_synthetic_artifacts(clean(), **kw)


def test_disjoint_tissue_numbers():
    tissue = xr.DataArray(
        [[0, 1], [0, 3]], dims=["segmentation_type", "pixel"], coords={"segmentation_type": ["A", "B"]}
    )
    with pytest.raises(RuntimeError, match="distinct tissue"):
        steps.get_tissue_properties(tissue, [760, 850])


def test_nonfinite_correlations_must_not_be_reported(monkeypatch):
    x = clean().isel(wavelength=0)

    class Model:
        def __init__(self, **kw):
            pass

        def fit(self, x, y):
            pass

        def transform(self, x, y):
            return x.T, y.T

    monkeypatch.setattr(import_module("cedalion.sigdecomp.multimodal.tcca"), "tCCA", Model)
    monkeypatch.setattr(np, "corrcoef", lambda *a: np.full((2, 2), np.nan))
    with pytest.raises(RuntimeError, match="Undefined multimodal"):
        steps.multimodal_decomposition(x, x, "tCCA")


def test_unmatched_stickers(tmp_path, monkeypatch):
    import trimesh
    from cedalion.geometry.photogrammetry.processors import ColoredStickerProcessor

    with pytest.raises(RuntimeError, match="Unknown photogrammetry"):
        steps.photogrammetry_coregistration("file", None, method="unknown")
    path = tmp_path / "scan.ply"
    trimesh.creation.icosphere(subdivisions=1).export(path)
    monkeypatch.setattr(
        ColoredStickerProcessor,
        "process",
        lambda self, surface: (SimpleNamespace(label=SimpleNamespace(values=["A"])), None),
    )
    with pytest.raises(RuntimeError, match="Unknown sticker"):
        steps.photogrammetry_coregistration(
            path, None, scan_crs="digitized", scan_unit="mm", colors={}, label_mapping={"missing": "S1"}
        )
