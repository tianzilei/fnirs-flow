"""Adapter discovery and import/export failures preserve signal identity and existing files."""

import os
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from fnirs_flow import adapters
from fnirs_flow.adapters import (
    analyzir_export as r,
)
from fnirs_flow.adapters import (
    homer3_import as homer,
)
from fnirs_flow.adapters import (
    localization_import as loc,
)
from fnirs_flow.adapters import (
    nirs_spm_tools as tools,
)
from fnirs_flow.adapters import (
    nirsspm_projection as projection,
)
from fnirs_flow.adapters import (
    shimadzu_layout,
)
from fnirs_flow.adapters.backend_registry import BackendRegistry, LazyAdapterPool
from fnirs_flow.adapters.backend_worker_profiles import BackendWorkerProfile


def test_lazy_layout_compatibility(monkeypatch, tmp_path):
    monkeypatch.delitem(vars(adapters), "read_nirs_spm_ini", raising=False)
    assert adapters.read_nirs_spm_ini is shimadzu_layout.read_nirs_spm_ini
    assert vars(adapters)["read_nirs_spm_ini"] is adapters.read_nirs_spm_ini
    file = tmp_path / "test.ini"
    file.write_text("[Probe]\nChannels=2\n")
    assert adapters.read_nirs_spm_ini(file) == shimadzu_layout.read_shimadzu_layout(file)


def test_failed_detector_is_not_a_usable_backend(tmp_path):
    registry = BackendRegistry()
    registry.register("missing", "missing:Adapter", detector=Mock(side_effect=ImportError()))
    registry.register("qc", "fnirs_flow.adapters.qc_metrics:QCMetricsCalculator")
    assert registry.list_available() == ["qc"]
    pool = LazyAdapterPool(registry)
    a = pool.get("qc")
    assert a is pool.get("qc")
    pool.unload("qc")
    registry.unload("qc")
    assert not pool.has("qc") and a is not pool.get("qc")
    pool.unload_all()
    assert not pool.items()
    with pytest.raises(ValueError, match="BACKEND_WORKER_UNAVAILABLE"):
        BackendWorkerProfile("qc", tmp_path / "missing").inspect([])


def test_invalid_metadata_cannot_be_rendered_as_measurements(tmp_path):
    assert projection._parse_float("2 mm") is loc._parse_float("unknown") is None
    with pytest.raises(ValueError, match="must be numeric"):
        r._r_number("1 ms", "window")
    assert homer._parse_homer3_params("{bad}") == {"positional": ["{bad}"]}
    assert homer._try_parse_value("[x]") == "[x]"
    with pytest.raises(ValueError, match="PATTERN_INVALID"):
        tools.inventory_fnirs_filenames(tmp_path, tmp_path / "output", filename_pattern="(")
    input_file = tmp_path / "broken.txt"
    input_file.write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="HEADER_ENCODING_ERROR"):
        tools._inspect_nirs_spm_header(input_file, tmp_path, encoding="utf8", include_subject_id=False)


@pytest.mark.parametrize(
    "writer,payload", [(loc._atomic_write_text, "replaced"), (loc._atomic_write_rows, [dict(channel=2)])]
)
@pytest.mark.parametrize("vanished", [False, True])
def test_cancelled_localization_publish_keeps_prior_mapping(tmp_path, monkeypatch, writer, payload, vanished):
    path = tmp_path / "map.csv"
    path.write_text("original")

    def fail(source, destination):
        assert Path(destination) == path
        if vanished:
            Path(source).unlink()
        raise InterruptedError("cancelled")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(InterruptedError, match="cancelled"):
        writer(path, payload)
    assert path.read_text() == "original" and list(tmp_path.iterdir()) == [path]


def test_projection_cannot_proceed_without_numeric_backend(monkeypatch):
    monkeypatch.setitem(sys.modules, "numpy", None)
    monkeypatch.setitem(sys.modules, "scipy.io", None)
    with pytest.raises(ImportError, match="requires numpy"):
        projection._require_numpy()
    with pytest.raises(ImportError, match="requires scipy"):
        projection._require_loadmat()
