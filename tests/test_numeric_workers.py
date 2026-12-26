"""Exercise both ends of the file protocol without a dedicated backend install."""

import subprocess
import sys
import warnings
from contextlib import ExitStack
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from fnirs_flow.execution import backend_worker as w
from fnirs_flow.execution import backend_worker_router as r


def cache(p):
    return w.CacheStep(p, w.SourceFingerprint("record.snirf", "a" * 64, (1,)), "read_run", {})


def setup(p):
    r.write_envelope(p / "init.json", dict(backend="x", adapter_args=r.encode_value({}), threads=1))


def test_roundtrip_process(tmp_path, monkeypatch):
    setup(tmp_path)
    a = NS(artifacts=NS(all=lambda: []), versions={"reader": "1"})
    obj = object()

    def read(adapter, raw, pars):
        assert adapter is a and raw == "in.snirf"
        warnings.warn("missing wavelength", RuntimeWarning, stacklevel=2)
        return obj

    def execute(op, ctx):
        assert ctx.raw is obj
        if op == "glm":
            raise r.GLMInputDataError("flat", {"bad": 2})
        return np.float32(0.25)

    monkeypatch.setattr(
        w, "ExecutionService", lambda: NS(_create_backend_adapter=lambda *a0: a, dispatcher=NS(execute=execute))
    )
    monkeypatch.setattr(w, "read_recording", read)
    monkeypatch.setattr(w, "get_registry", lambda: None)

    def commands():
        ref = None
        for n, op in enumerate(["read_run", "od", "glm", "foreign"]):
            raw = "in.snirf" if not n else ref
            if op == "foreign":
                raw = r.WorkerValue("y", ref.token, "object")
            r.write_envelope(
                tmp_path / "request.json",
                dict(
                    backend="x",
                    sequence=n,
                    raw=r.encode_value(raw),
                    parameters=r.encode_value({"recording_index": 1}),
                    operation=op,
                    cache=r.encode_value(asdict(cache(tmp_path))) if not n else None,
                ),
            )
            yield "run" + "\n"
            response = r.read_envelope(tmp_path / "response.json")
            assert response["sequence"] == n and response["versions"] == {"reader": "1"}
            if not n:
                ref = r.decode_value(response["result"])
                assert ref.backend_id == "x"
                assert response["cache"]["status"] == "bypass"
                assert any("missing wavelength" in m for m in response["warnings"])
            elif n == 1:
                assert r.decode_value(response["result"]) == 0.25
            elif n == 2:
                assert response["error"]["details"] == {"bad": 2}
            else:
                assert "HANDOFF_UNSUPPORTED" in response["error"]["message"]

    monkeypatch.setattr(sys, "stdin", commands())
    w.serve(tmp_path)


@pytest.mark.parametrize("wrong", [False, True])
def test_bad_command(tmp_path, monkeypatch, wrong):
    setup(tmp_path)
    r.write_envelope(tmp_path / "request.json", dict(backend="other"))
    monkeypatch.setattr(sys, "stdin", ["run\n" if wrong else "exit\n"])
    with pytest.raises(ValueError, match="wrong backend|Invalid backend worker command"):
        w.serve(tmp_path)


def test_native_scalar_bits(tmp_path):
    data = np.array([0.0, -0.0, 5e-324, np.inf, np.nan], dtype=">f8")[::-1]
    value = {(tmp_path, 2): [data, np.int64(2**62 + 1), -0.0, True, None]}
    out = r.decode_value(r.encode_value(value))
    a, i, z, b, n = out[(tmp_path, 2)]
    assert (
        a.tobytes() == data.tobytes() and a.dtype == data.dtype and i == 2**62 + 1 and np.signbit(z) and b and n is None
    )
    with pytest.raises(TypeError):
        r.encode_value(np.array([None]))
    with pytest.raises(ValueError):
        r.decode_value({"?": []})
    f = tmp_path / "wrong.json"
    f.write_text("[]")
    with pytest.raises(ValueError):
        r.read_envelope(f)


@pytest.mark.parametrize("stage", ["sequence", "timeout", "exit", "glm", "wrong", "normal", "broken", "none"])
def test_client(monkeypatch, tmp_path, stage):
    process = Mock()
    process.poll.return_value = 1 if stage == "exit" else None
    monkeypatch.setattr(r.subprocess, "Popen", lambda *args, **kwargs: process)
    with ExitStack() as stack:
        router = r.BackendWorkerRouter(
            {"x": NS(backend_id="x", python=sys.executable, timeout=-1)}, stack, {"outdir": tmp_path}, lambda: None, 1
        )
        worker = router.get("x")
        assert worker is router.get("x") and router.get("y") is None
        if stage == "broken":
            process.stdin.close.side_effect = BrokenPipeError()
            process.wait.side_effect = [subprocess.TimeoutExpired("mock", 0.5), 0]
        elif stage == "none":
            process.stdin = None
        elif stage in ("exit", "timeout"):
            with pytest.raises(RuntimeError if stage == "exit" else TimeoutError):
                worker.execute("read_run", None, {})
        else:
            ref = r.WorkerValue("x", 1, "Recording")
            response = dict(
                sequence=0 if stage == "sequence" else 1,
                backend="x",
                artifacts=[],
                warnings=[],
                result=r.encode_value([ref, ref]),
                cache={"status": "hit", "key": "abc"},
            )
            if stage in ("glm", "wrong"):
                response["error"] = dict(
                    type="GLMInputDataError" if stage == "glm" else "TypeError", message="rank", details={"n": 1}
                )
            r.write_envelope(worker.directory / "response.json", response)
            c = cache(tmp_path)
            if stage == "normal":
                x, y = worker.execute("glm", None, {}, c)
                assert x is y and c.key == "abc" and c.status == "hit"
            else:
                with pytest.raises(dict(glm=r.GLMInputDataError, wrong=TypeError, sequence=ValueError)[stage]) as error:
                    worker.execute("glm", None, {}, c)
                if stage == "glm":
                    assert error.value.details == {"n": 1}
    if stage == "broken":
        process.kill.assert_called_once()
