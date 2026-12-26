"""Short-lived worker for an explicitly requested test of one Python Atom."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from fnirs_flow.execution.operation_contracts import OperationContext
from fnirs_flow.execution.python_atoms import invoke_python_atom
from fnirs_flow.registry.local_atoms import parse_local_method_atoms
from fnirs_flow.registry.python_atoms import fingerprint, inspect_python_atom


class TrialLog(io.StringIO):
    def write(self, text: str) -> int:
        super().write(text[:max(0, 4000 - self.tell())])
        return len(text)


def _signal(schema: str, path: str | None) -> Any:
    import mne
    import numpy as np

    if schema not in {"RawData", "OpticalDensityData", "HaemoglobinData"}:
        raise ValueError(f"Standalone input {schema} requires an upstream Flow. Test this Atom in a Flow.")
    if path:
        from fnirs_flow.adapters.mne_nirs_io import read_raw_snirf

        raw = read_raw_snirf(path, preload=True, verbose=False)
        kinds = set(raw.get_channel_types())
        if schema == "RawData" or (schema == "HaemoglobinData" and kinds & {"hbo", "hbr"}):
            return raw
        if "fnirs_od" not in kinds:
            if "fnirs_cw_amplitude" not in kinds:
                raise ValueError(f"Cannot derive {schema} from the recorded channel types.")
            raw = mne.preprocessing.nirs.optical_density(raw, verbose=False)
        if schema == "HaemoglobinData":
            return mne.preprocessing.nirs.beer_lambert_law(raw)
        return raw

    names = ["S1_D1 760", "S1_D1 850"]
    kind = {"RawData": "fnirs_cw_amplitude", "OpticalDensityData": "fnirs_od"}.get(schema)
    t = np.arange(600) / 10
    data = np.vstack((np.sin(t), np.cos(t))) * 0.01 + 0.005
    if schema == "RawData":
        data = np.exp(-data)
    if not kind:
        names = ["S1_D1 hbo", "S1_D1 hbr"]
        data *= 1e-4
    info = mne.create_info(names, 10, [kind, kind] if kind else ["hbo", "hbr"])
    for channel, wavelength in zip(info["chs"], [760, 850], strict=True):
        channel["loc"][:9] = [0.015, 0, 0, 0, 0, 0, 0.03, 0, 0]
        if kind:
            channel["loc"][9] = wavelength
    return mne.io.RawArray(data, info, verbose=False)


def _summary(value: Any) -> str:
    if hasattr(value, "n_times") and hasattr(value, "ch_names"):
        return f"{type(value).__name__} · {len(value.ch_names)} channels × {value.n_times} samples"
    return type(value).__name__


def _preview(value: Any) -> str:
    if hasattr(value, "get_data") and hasattr(value, "ch_names"):
        import numpy as np

        values = value.get_data(picks=[0], stop=6)[0]
        return f"{value.ch_names[0]} · " + ", ".join(f"{x:.5g}" for x in np.asarray(values))
    return repr(value)[:1200]


def run_trial(content: str, path: str | None, directory: Path) -> dict[str, Any]:
    from fnirs_flow.adapters.mne_nirs_adapter import MneNirsAdapter

    start = time.monotonic()
    templates = parse_local_method_atoms(Path("atom.py"), content)
    inspect_python_atom(content, templates, required=True)
    template = templates[0]
    required = [port for port in template.input_ports if port.required]
    if len(required) > 1:
        raise ValueError("Multiple required inputs need connected upstream nodes. Test this Atom in a Flow.")
    port = next(iter(required or template.input_ports), None)
    signal = _signal(port.port_schema, path) if port else None
    inputs = {port.name: signal} if port else {}
    parameters = {**template.default_config, "_inputs": inputs, "_declared_operation": template.operation}
    context = OperationContext(adapter=MneNirsAdapter(outdir=directory), raw=signal, parameters=parameters)
    input_summary = f"{port.port_schema} · {_summary(signal)}" if port else "No input ports"
    log = TrialLog()
    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        value = invoke_python_atom(content, template.implementation_callable or "execute", context)
        if len(template.output_ports) > 1:
            if not isinstance(value, dict) or any(p.name not in value for p in template.output_ports if p.required):
                raise ValueError("Return a dictionary keyed by the declared output ports.")
        for output in template.output_ports:
            data = value.get(output.name) if isinstance(value, dict) else value
            if data is None:
                if output.required:
                    raise ValueError(f"Missing required output {output.name}.")
                continue
            if output.port_schema in {"RawData", "OpticalDensityData", "HaemoglobinData"}:
                if not hasattr(data, "get_channel_types") or not getattr(data, "n_times", 0):
                    raise ValueError(f"Output {output.name} needs an MNE signal for {output.port_schema}.")
                kinds = set(data.get_channel_types())
                if ((output.port_schema == "OpticalDensityData" and "fnirs_od" not in kinds)
                        or (output.port_schema == "HaemoglobinData" and not kinds & {"hbo", "hbr"})):
                    raise ValueError(f"Output {output.name} is missing {output.port_schema} channels.")
        return {
            "input_summary": input_summary, "output_summary": _summary(value),
            "preview": _preview(value), "log": log.getvalue(),
            "duration_ms": int((time.monotonic() - start) * 1000), "sha256": fingerprint(content),
        }


def main() -> None:
    directory = Path.cwd()
    try:
        payload = json.loads(sys.stdin.buffer.read())
        result = run_trial(payload["content"], payload["path"], directory)
    except BaseException as exc:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "atom.py"]
        location = f"Line {frames[-1].lineno} · " if frames else ""
        result = {"error": location + type(exc).__name__ + " · " + str(exc)[:800]}
    (directory / "result.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main()
