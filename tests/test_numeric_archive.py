"""Check consistency of synthetic recording identities, result snapshots and storage metadata."""

import json
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.application import run_exports as e


def sample():
    run = dict(run_id="sub1", status="completed")
    job = dict(
        project_id="demo",
        attempt_id="run",
        status="completed",
        result=dict(attempt_id="run", total_runs=1, failed=0, successful=1, runs=[run]),
    )
    summary = dict(attempt_id="run", run_results=[run], successful_runs=1)
    return job, summary


@pytest.mark.parametrize("fault", ["duplicate", "different", "numeric", "skipped", "missing", "ok"])
def test_receipts(fault):
    a, s = sample()
    p = [dict(snapshot_id="S1")]
    if fault == "duplicate":
        s["run_results"] *= 2
    if fault == "different":
        a["snapshot_id"] = "S2"
    if fault == "numeric":
        p[0]["snapshot_id"] = 1
    if fault == "skipped":
        s["skipped_runs"] = 1
    if fault == "missing":
        s["run_results"] = []
    args = ("run", a, s, dict(run_id="run"), p)
    if fault == "ok":
        assert e._run_identity(*args) == ("S1", {"sub1"})
    else:
        with pytest.raises(e.RunExportError):
            e._run_identity(*args)


def test_different_committed_coverage():
    a, _ = sample()
    with pytest.raises(ValueError, match="recordings"):
        e._assert_committed_identity(a, a, "S1", {"sub2"})
    e._assert_committed_identity(dict(a, status="queued", result={}), a, "S1", set())
    assert e._bound_confirmation(dict(approval_status="confirmed", confirmation=dict(plan=[])), set()) == (None, None)
    with pytest.raises(e.RunExportError):
        e.validate_formal_run_id("")
    assert e.read_formal_run_package(NS(project_exists=lambda p: False), "demo", "run") is None
    store = NS(get=lambda name: None)
    with pytest.raises(ValueError, match="operator"):
        e.archive_formal_run(store, "demo", "run", archived_by="  ")
    assert e.archive_formal_run(store, "demo", "run", archived_by="operator") is None
    with pytest.raises(e.RunExportError):
        e.archive_formal_run(NS(get=lambda name: {}), "demo", "", archived_by="operator")


@pytest.mark.parametrize(
    "case", ["both", "reference", "signature", "invalid", "old", "missing", "wrong", "approval", "ok"]
)
def test_provenance(tmp_path, case):
    target = tmp_path / "outputs/attempts/run"
    results = target / "results"
    results.mkdir(parents=True)
    seal = dict(
        run_id="wrong" if case == "wrong" else "run",
        snapshot_id="S1",
        confirmation=None if case == "approval" else {"plan": "demo"},
    )
    ref = dict(
        schema_version=0 if case == "old" else 1,
        run_id="run",
        project_id="other" if case == "invalid" else "demo",
        snapshot_id="S2",
        sha256="f" * 64,
    )
    if case == "signature":
        ref["archived_by"] = "operator"
    if case in ("both", "reference", "signature", "invalid", "old"):
        (target / e._ARCHIVE_REFERENCE).write_text(json.dumps(ref))
    if case in ("both", "wrong", "approval", "ok"):
        (results / "run_archive.json").write_text(json.dumps(seal))
    args = (tmp_path, tmp_path / "external", "demo", "run", "S1")
    if case == "ok":
        assert e.read_archived_run_approval(*args) == {"plan": "demo"}
    else:
        with pytest.raises(ValueError):
            e.read_archived_run_approval(*args)


@pytest.mark.parametrize("mode", ["legacy", "unknown", "current", "corrupt"])
def test_shared_inputs(tmp_path, mode):
    name = "compiled/flow.json"
    with pytest.raises(ValueError):
        e._compiled_object(tmp_path, name, "")
    files = {name: "f" * 64}
    f = e._compiled_object(tmp_path, name, files[name])
    f.parent.mkdir(parents=True)
    f.write_text("mismatch")
    with pytest.raises(ValueError):
        e._store_compiled_inputs(tmp_path, tmp_path, files)
    results = tmp_path / "attempts/run1/results"
    results.mkdir(parents=True)
    seal = {"files": files}
    if mode == "current":
        seal["compiled_storage"] = e._COMPILED_STORAGE
    if mode == "unknown":
        seal["compiled_storage"] = "unknown"
    (results / "run_archive.json").write_text("{" if mode == "corrupt" else json.dumps(seal))
    e._remove_unreferenced_compiled_inputs(tmp_path, files)
    assert f.exists() == (mode != "legacy")
