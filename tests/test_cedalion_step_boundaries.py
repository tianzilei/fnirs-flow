"""Exercise actual optode geometry and time masks on the hash-pinned tapping example."""

import os
from unittest.mock import Mock

import numpy as np
import pytest

from fnirs_flow.adapters import cedalion_steps as steps
from fnirs_flow.adapters.cedalion_adapter import CedalionAdapter

cd = pytest.importorskip("cedalion.data")


def test_index_and_operation_failures_preserve_backend_exception(monkeypatch):
    import cedalion.io
    import cedalion.nirs.common
    import cedalion.sigproc.frequency
    import cedalion.sigproc.motion
    import cedalion.sigproc.quality

    monkeypatch.setattr(cedalion.io, "read_snirf", lambda _: ["first"])
    with pytest.raises(RuntimeError, match="recording_index=1.*1 recordings"):
        steps.read_snirf("example", recording_index=1)
    for module, name, operation, args in [
        (cedalion.nirs.common, "split_long_short_channels", steps.split_long_short_channels, (None, None)),
        (cedalion.nirs.common, "channel_distances", steps.compute_channel_distances, (None, None)),
        (cedalion.nirs.common, "get_extinction_coefficients", steps.get_extinction_coefficients, ([760, 850],)),
        (cedalion.sigproc.motion, "spline", steps.motion_correction_spline, (None, None)),
        (cedalion.sigproc.motion, "tddr", steps.motion_correction_tddr, (None,)),
        (cedalion.sigproc.quality, "sci", steps.compute_sci, (None,)),
        (cedalion.sigproc.quality, "psp", steps.compute_psp, (None,)),
        (cedalion.sigproc.frequency, "freq_filter", steps.apply_filter, (None,)),
    ]:
        error = ValueError("incompatible signal")
        monkeypatch.setattr(module, name, Mock(side_effect=error))
        with pytest.raises(RuntimeError, match="incompatible signal") as exc:
            operation(*args)
        assert exc.value.__cause__ is error


@pytest.mark.skipif(os.environ.get("FNIRS_CEDALION_REFERENCES") != "1", reason="Requires the Cedalion tapping fixture")
def test_integrated_distance_and_clean_spline():
    import xarray as xr

    adapter = CedalionAdapter()
    assert adapter.capabilities["installed"] and adapter.capabilities["compatible"]
    rec = cd.get_fingertapping()
    ts = rec.get_timeseries("amp").isel(time=slice(0, 200))
    xyz = rec.geo3d
    lengths = steps.compute_channel_distances(ts, xyz).pint.to("mm").pint.dequantify().values
    long, short = adapter.split_long_short_channels(ts, xyz, 15.0)
    np.testing.assert_array_equal(long.channel.values, ts.channel.values[lengths >= 15])
    np.testing.assert_array_equal(short.channel.values, ts.channel.values[lengths < 15])
    assert len(long.channel) + len(short.channel) == len(ts.channel)
    od = adapter.to_optical_density(rec).get_timeseries("od").isel(time=slice(0, 200), channel=slice(0, 2))
    mask = xr.ones_like(od.pint.dequantify(), dtype=bool)
    corrected = adapter.motion_correction_spline(od, mask)
    np.testing.assert_array_equal(corrected.pint.dequantify().values, od.pint.dequantify().values)
    for invalid in (0, -1, np.nan, True):
        with pytest.raises(ValueError, match="threshold"):
            adapter.split_long_short_channels(ts, xyz, invalid)
    with pytest.raises(ValueError, match="time"):
        adapter.motion_correction_spline(od, mask.assign_coords(time=mask.time[::-1]))
    with pytest.raises(ValueError, match="smoothing"):
        adapter.motion_correction_spline(od, mask, p=1.5)
    with pytest.raises(ValueError, match="binary"):
        adapter.motion_correction_spline(od, mask.astype(float) * 2)
