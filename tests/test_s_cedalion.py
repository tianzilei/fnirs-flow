"""Optional Cedalion operations must report an unavailable backend, never substitute outputs."""

import builtins
from types import SimpleNamespace

import pytest

from fnirs_flow.adapters import cedalion_capabilities as caps
from fnirs_flow.adapters import cedalion_steps as steps
from fnirs_flow.adapters.cedalion_io import CedalionDataContract as IO


@pytest.fixture
def unavailable(monkeypatch):
    previous = builtins.__import__

    def load(name, *a, **kw):
        if name.partition(".")[0] == "cedalion":
            raise ModuleNotFoundError("cedalion unavailable")
        return previous(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", load)


@pytest.mark.parametrize(
    "run",
    [
        lambda: steps.read_snirf("file.snirf"),
        lambda: steps.intensity_to_od(None),
        lambda: steps.od_to_concentration(None),
        lambda: steps.compute_sci(None),
        lambda: steps.apply_filter(None),
        lambda: steps.motion_correction_tddr(None),
        lambda: steps.get_extinction_coefficients([760, 850]),
        lambda: steps.compute_channel_distances(None, None),
        lambda: steps.split_long_short_channels(None, None),
        lambda: steps.create_head_model("folder"),
        lambda: steps.get_tissue_properties(None, [760, 850]),
        lambda: steps.run_forward_model(None, None, None, fluence_path="data"),
        lambda: steps.reconstruct_image(None, None),
        lambda: steps.spoc_decomposition(None, None),
        lambda: steps.ica_decomposition(None),
        lambda: steps.multimodal_decomposition(None, None),
        lambda: steps.generate_synthetic_hrf(None, [0]),
        lambda: steps.generate_synthetic_artifacts(None),
        lambda: steps.extract_epoch_features(None),
        lambda: steps.compute_psp(None),
        lambda: steps.motion_correction_spline(None, None),
        lambda: steps.create_glm_basis_function(),
        lambda: steps.create_glm_design_matrix(None, None, timeseries=None),
        lambda: steps.fit_glm(None, None),
        lambda: steps.photogrammetry_coregistration("scan.ply", None),
    ],
)
def test_operation_requires_its_own_backend(run, unavailable):
    with pytest.raises(ImportError, match="Cedalion"):
        run()


def test_unreadable_metadata_and_unavailable_export(tmp_path, monkeypatch, unavailable):
    info = {"installed": True, "compatible": False, "limitations": ["unavailable"]}
    monkeypatch.setattr(caps, "detect_cedalion", lambda: info.copy())
    assert caps.get_cedalion_info() == info
    dest = tmp_path / "result.snirf"
    with pytest.raises(ImportError, match="conversion"):
        IO.recording_to_snirf(object(), dest)
    assert not dest.exists()

    class Broken:
        def get_timeseries(self, *args):
            raise TypeError("no primary series")

    assert IO.get_wavelengths(SimpleNamespace(timeseries={})) == []
    assert IO.get_chromophores(Broken()) == IO.get_channel_labels(Broken()) == []
    assert IO.get_sampling_frequency(Broken()) == 0
