"""A slow, successful publication must not invalidate independent requests."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from fnirs_flow.api.app import app
from fnirs_flow.application import atom_imports
from fnirs_flow.registry import atom_templates, local_atoms
from tests.test_api_atom_import import DEFINITION, ENDPOINT


def test_slow_writer_and_independent_imports(tmp_path, monkeypatch):
    writers = 6
    gate = Barrier(writers)
    publish = atom_imports._publish

    def slow_first(target, data):
        if not list(tmp_path.glob("*.json")):
            time.sleep(1.8)
        publish(target, data)

    def upload(i):
        obj = dict(DEFINITION, template_id=f"concurrent_{i}", default_config={"scale": i + 0.125})
        gate.wait(timeout=20)
        return TestClient(app).post(ENDPOINT, json={"filename": "scaled.json", "content": json.dumps(obj)})

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(atom_templates, "settings", replace(atom_templates.settings, local_atom_dir=tmp_path))
            scoped.setattr(atom_imports, "_publish", slow_first)
            with ThreadPoolExecutor(max_workers=writers) as pool:
                results = list(pool.map(upload, range(writers)))
            assert [r.status_code for r in results] == [200] * writers
            assert len(list(tmp_path.glob("*.json"))) == writers
            for i in range(writers):
                obj, _ = atom_imports.read_preset(f"concurrent_{i}")
                assert obj["default_config"] == {"scale": i + 0.125}
    finally:
        atom_templates.refresh_method_atom_templates(write_state=False)


@pytest.mark.parametrize("fields", ['"scale": 1, "scale": 1000', '"scale": 1e999', '"scale":[1, -1e999]'])
@pytest.mark.parametrize("filename", ["declaration.json", "declaration.py"])
def test_ambiguous_or_overflowed_parameters_are_not_usable(fields, filename):
    record = json.dumps(DEFINITION)[:-1] + ', "default_config": {' + fields + "}}"
    if filename.endswith(".py"):
        record = "METHOD_ATOM = " + record
    with pytest.raises(ValueError):
        local_atoms.parse_local_method_atoms(Path(filename), record)


def test_numeric_and_string_keys_cannot_collapse_during_persistence():
    record = dict(DEFINITION, default_config={1: 0.5, "1": 5.0})
    with pytest.raises(ValueError, match="keys must be strings"):
        local_atoms.parse_local_method_atoms(Path("atom.py"), f"METHOD_ATOM = {record!r}")


def test_file_lock_tracks_publication_progress_and_limits_churn(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from fnirs_flow.infrastructure.concurrency import try_open_file_lock

    elapsed = 0.0

    def tick(delay):
        nonlocal elapsed
        elapsed += delay
        ns = int((1000 + elapsed) * 1e9)
        os.utime(tmp_path, ns=(ns, ns))
        if elapsed >= 2:
            other.close()

    monkeypatch.setattr(atom_imports, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=tick))
    with try_open_file_lock(tmp_path / ".import.lock") as other, atom_imports._import_lock(tmp_path):
        assert elapsed >= 2

    def churn(delay):
        nonlocal elapsed
        elapsed += 1
        os.utime(tmp_path, (elapsed, elapsed))

    monkeypatch.setattr(atom_imports.time, "sleep", churn)
    with try_open_file_lock(tmp_path / ".import.lock"), pytest.raises(atom_imports.AtomConflict):
        atom_imports._import_lock(tmp_path)
    assert 32 <= elapsed < 34


def test_preserved_timestamps_cannot_reuse_prior_calibration(tmp_path, monkeypatch):
    import os

    source = tmp_path / "manual.json"

    def write(gain):
        source.write_text(json.dumps(dict(DEFINITION, default_config={"gain": gain})))

    write(1.25)
    saved = source.stat()
    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(atom_templates, "settings", replace(atom_templates.settings, local_atom_dir=tmp_path))

            def gain():
                return atom_templates.create_method_atom_library().get(DEFINITION["template_id"]).default_config["gain"]

            assert gain() == 1.25
            write(9.75)
            os.utime(source, ns=(saved.st_atime_ns, saved.st_mtime_ns))
            assert gain() == 9.75
    finally:
        atom_templates.refresh_method_atom_templates(write_state=False)


def test_unchanged_bad_declarations_keep_reporting_errors(tmp_path):
    (tmp_path / "invalid.json").write_text('{"scale": 9, "scale": 0}')

    def refresh():
        return atom_templates.refresh_method_atom_templates(write_state=False, local_atom_dir=str(tmp_path))

    first = refresh()
    again = refresh()
    assert not again["local_changed"]
    assert first["local_errors"] and again["local_errors"] == first["local_errors"]
    first["local_errors"].clear()
    assert refresh()["local_errors"]
    (tmp_path / "invalid.json").unlink()
    assert refresh()["local_errors"] == []


def test_unreadable_declaration_remains_visible_in_diagnostics(tmp_path, monkeypatch):
    (tmp_path / "unreadable.json").write_text(json.dumps(DEFINITION))

    def unavailable(*args, **kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "open", unavailable)
    result = local_atoms.discover_local_method_atom_templates(tmp_path)
    assert not result.templates and "locked" in result.errors[0]
