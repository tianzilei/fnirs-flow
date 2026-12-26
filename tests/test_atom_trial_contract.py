"""Exercise the standalone trial worker with small, local example atoms."""

import io
import json
from hashlib import sha256
from types import SimpleNamespace

import numpy as np
import pytest

from fnirs_flow.execution import atom_trial as worker


def port(name="signal", schema="RawData", direction="in", required=True):
    return dict(name=name, schema=schema, direction=direction, required=required)


def script(ports, body):
    definition = dict(
        template_id="unit_test",
        name="Unit test",
        category="validation",
        atom_type="unit_test",
        operation="unit_test",
        ports=ports,
    )
    return f"METHOD_ATOM = {definition!r}\ndef execute(context):\n    {body}\n"


@pytest.mark.parametrize("schema", ["RawData", "OpticalDensityData", "HaemoglobinData"])
def test_trial_preserves_signal_schema_and_caps_logs(tmp_path, schema):
    code = script([port(schema=schema), port("out", schema, "out")], "print('x'*4200)\n    return context.raw")
    result = worker.run_trial(code, None, tmp_path)
    assert result["log"] == "x" * 4000
    assert result["input_summary"].startswith(schema)
    assert "2 channels" in result["output_summary"] and "S1_D1" in result["preview"]
    assert result["sha256"] == sha256(code.encode()).hexdigest()


@pytest.mark.parametrize(
    "original,target,expected",
    [
        ("RawData", "RawData", "fnirs_cw_amplitude"),
        ("RawData", "OpticalDensityData", "fnirs_od"),
        ("RawData", "HaemoglobinData", "hbo"),
        ("OpticalDensityData", "OpticalDensityData", "fnirs_od"),
        ("OpticalDensityData", "HaemoglobinData", "hbo"),
        ("HaemoglobinData", "HaemoglobinData", "hbr"),
    ],
)
def test_conversions(monkeypatch, original, target, expected):
    from fnirs_flow.adapters import mne_nirs_io

    raw = worker._signal(original, None)
    initial = raw.get_data()
    monkeypatch.setattr(mne_nirs_io, "read_raw_snirf", lambda *a, **kw: raw)
    result = worker._signal(target, "sample.snirf")
    assert expected in result.get_channel_types()
    assert np.isfinite(result.get_data()).all()
    np.testing.assert_equal(initial, raw.get_data())


def test_inverting_concentration_is_unsupported(monkeypatch):
    from fnirs_flow.adapters import mne_nirs_io

    monkeypatch.setattr(mne_nirs_io, "read_raw_snirf", lambda *a, **kw: worker._signal("HaemoglobinData", None))
    with pytest.raises(ValueError):
        worker._signal("OpticalDensityData", "example")


@pytest.mark.parametrize(
    "ports,body",
    [
        ([port(schema="Custom")], "return 1"),
        ([port(), port("other")], "return 1"),
        ([port(), port("od", "OpticalDensityData", "out")], "return context.raw"),
        ([port(), port("hemo", "HaemoglobinData", "out")], "return context.raw"),
        ([port(direction="out")], "return 1"),
        ([port("required", "Metrics", "out")], "return {}"),
        ([port("required", "Metrics", "out")], "return {'required':None}"),
        ([port(direction="out"), port("b", "Metrics", "out")], "return {}"),
    ],
)
def test_invalid_trial_results(tmp_path, ports, body):
    with pytest.raises(ValueError):
        worker.run_trial(script(ports, body), None, tmp_path)


def test_optional_port_and_mapping_output(tmp_path):
    code = script([port("score", "Metrics", "out"), port(direction="out", required=False)], "return {'score':3}")
    result = worker.run_trial(code, None, tmp_path)
    assert result["input_summary"] == "No input ports"
    assert result["output_summary"] == "dict" and result["preview"] == "{'score': 3}"


@pytest.mark.parametrize(
    "body,check", [("return 7", "7"), ("raise ValueError('bad datum')", "Line 3"), ("", "JSONDecodeError")]
)
def test_main(tmp_path, monkeypatch, body, check):
    monkeypatch.chdir(tmp_path)
    value = (
        json.dumps(dict(content=script([port("result", "Metrics", "out")], body), path=None)).encode() if body else b"{"
    )
    monkeypatch.setattr(worker.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(value)))
    worker.main()
    record = json.loads((tmp_path / "result.json").read_text())
    assert check in record.get("preview", record.get("error"))
