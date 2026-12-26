"""Ensure a project summary cannot stand in for a verified result payload."""

import hashlib
import json
import stat
import zipfile

import pytest

from fnirs_flow.infrastructure import project_bundle as bundles

Error = bundles.ProjectBundleError


@pytest.fixture
def manager(tmp_path):
    return bundles.ProjectBundleManager(tmp_path / "store", retained_versions=-1)


def archive(manager, *, project=None, change=None, link=False, duplicate=False, omit=False):
    path = manager.bundle_path("demo")
    payload = json.dumps(project if project is not None else {"id": "demo", "name": "original"}).encode()
    info = dict(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
    header = dict(schema_version=bundles.BUNDLE_SCHEMA_VERSION, project_id="demo", revision=1,
                  files={"project.json": info})
    if change is not None:
        header = change(header)
    with zipfile.ZipFile(path, "w") as stream:
        if header is not None:
            stream.writestr(bundles.BUNDLE_MANIFEST, json.dumps(header))
        if not omit:
            member = zipfile.ZipInfo("project.json")
            if link:
                member.external_attr = (stat.S_IFLNK | 0o777) << 16
            stream.writestr(member, payload)
            if duplicate:
                with pytest.warns(UserWarning, match="Duplicate name"):
                    stream.writestr("project.json", payload)
    return path


@pytest.mark.parametrize("change", [
    lambda h: dict(h, files=[]), lambda h: dict(h, files={}), lambda h: dict(h, revision=True),
    lambda h: dict(h, project_id="different"), lambda h: dict(h, schema_version="unknown"),
    lambda h: dict(h, files={"project.json": {"size": 901}}),
    lambda h: dict(h, files={"project.json": {**h["files"]["project.json"], "sha256": "wrong"}}),
    lambda h: None, lambda h: [],
])
def test_manifest_mismatch_blocks_full_and_selective_reads(manager, change):
    path = archive(manager, change=change)
    with pytest.raises(Error):
        manager.verify(path, expected_project_id="demo")
    with pytest.raises(Error):
        manager.read_project_metadata("demo")
    assert not manager.workspace_path("demo").exists()


@pytest.mark.parametrize("opts", [dict(link=True), dict(duplicate=True)])
def test_ambiguous_payloads_are_never_selected(manager, opts):
    path = archive(manager, **opts)
    with pytest.raises(Error):
        manager.verify(path)
    with pytest.raises(Error):
        manager.read_project_metadata("demo")
    if opts.get("duplicate"):
        with pytest.raises(Error):
            manager.read_bundle_header(path)


@pytest.mark.parametrize("limit", [
    "MAX_BUNDLE_BYTES", "MAX_BUNDLE_FILES", "MAX_BUNDLE_UNCOMPRESSED_BYTES", "MAX_BUNDLE_MANIFEST_BYTES",
])
def test_size_limits_apply_before_materialization(manager, monkeypatch, limit):
    path = archive(manager)
    monkeypatch.setattr(bundles, limit, 1)
    for action in (manager.read_bundle_header, manager.verify):
        with pytest.raises(Error):
            action(path)
    with pytest.raises(Error):
        manager.read_project_metadata("demo")
    if limit == "MAX_BUNDLE_MANIFEST_BYTES":
        with pytest.raises(Error):
            manager.read_manifest(path)
    if limit == "MAX_BUNDLE_BYTES":
        with pytest.raises(Error):
            manager.read_committed_execution_jobs("demo")


def test_absent_and_invalid_project_metadata(manager):
    path = archive(manager, project=[])
    with pytest.raises(Error, match="object"):
        manager.read_project_metadata("demo")
    for change in (lambda h: [], lambda h: None, lambda h: dict(h, project_metadata={"name": 3})):
        path = archive(manager, change=change)
        with pytest.raises(Error):
            manager.read_bundle_header(path)
    path = archive(manager, change=lambda h: [])
    with pytest.raises(Error):
        manager.read_manifest(path)
    path = archive(manager, change=lambda h: dict(h, files={}), omit=True)
    assert manager.read_bundle_header(path)["revision"] == 1
    with pytest.raises(Error, match="no project"):
        manager.verify(path)
    path = archive(manager, project={"id": "demo", "name": 123})
    with pytest.raises(Error, match="field"):
        manager.read_bundle_header(path)


def test_list_and_committed_identity_agree(manager):
    assert manager.read_current_revision("demo") == 0
    assert manager.read_project_summary("demo.") is None
    assert manager.read_project_metadata("demo.") is None
    with pytest.raises(ValueError):
        bundles.validate_project_id("demo.")
    archive(manager, project={"id": "wrong"})
    assert manager.read_project_summary("demo")["integrity_status"] == "failed"
    assert manager.load_all(lazy=False)["demo"]["integrity_status"] == "failed"
    with pytest.raises(Error, match="identity"):
        manager.read_project_metadata("demo")
    archive(manager)
    assert manager.load_all(lazy=False)["demo"]["integrity_status"] == "verified"
    assert manager.read_project_metadata("demo")["name"] == "original"


def test_rollback_recovers_the_requested_revision(manager, tmp_path):
    with pytest.raises(Error):
        manager.save("demo", reason="empty")
    with pytest.raises(Error):
        manager.save_from_staging("demo", tmp_path, reason="empty")
    with pytest.raises(Error):
        manager.restore("demo", 1)
    with pytest.raises(Error):
        manager.extract_retained_to("demo", 1, tmp_path / "missing")
    workspace = manager.workspace_path("demo")
    workspace.mkdir(parents=True, exist_ok=True)
    for name in ("original", "modified"):
        (workspace / "project.json").write_text(json.dumps(dict(id="demo", name=name)))
        manager.save("demo", reason=name)
    assert manager.read_current_revision("demo") == 2
    manager.restore("demo", 1)
    assert manager.read_current_revision("demo") == 3
    assert manager.read_project_metadata("demo")["name"] == "original"


@pytest.mark.parametrize("state,commit,reason", [
    ({"head": {"commit_id": "abcd"}}, None, "HEAD"),
    ({"refs": {"heads": {"main": "abcd"}}}, None, "missing commit"),
    ({"refs": {"heads": {"main": "abcd"}}}, {"parents": ["bcde"]}, "parent"),
    ({"refs": {"heads": {"main": "abcd"}}}, {"design_object_id": "1234"}, "object"),
])
def test_incomplete_revision_graph(manager, tmp_path, state, commit, reason):
    path = tmp_path / "history.zip"
    with zipfile.ZipFile(path, "w") as stream:
        stream.writestr("history/state.json", json.dumps(state))
        if commit is not None:
            stream.writestr("history/commits/ab/cd.json", json.dumps(commit))
    with zipfile.ZipFile(path) as stream, pytest.raises(Error, match=f"(?i){reason}"):
        manager._verify_history_integrity(stream, stream.namelist())


@pytest.mark.parametrize("self_reference", [False, True], ids=["valid-chain", "tampered-self-parent"])
def test_single_tip_history_checks_revisited_parent(manager, tmp_path, self_reference):
    """Verify a chain and reject a rewritten parent link regardless of set traversal order."""
    from fnirs_flow.history.canonical import compute_commit_id, compute_object_id
    from fnirs_flow.history.models import DesignCommit

    obj = {"name": "baseline"}
    oid = compute_object_id(obj)

    def commit(message, parents):
        payload = DesignCommit(message=message, parents=parents, design_object_id=oid).model_dump(exclude={"commit_id"})
        return {"commit_id": compute_commit_id(payload), **payload}

    root = commit("initial", [])
    tip = commit("review", [root["commit_id"]])
    cid = tip["commit_id"]
    if self_reference:
        tip["parents"] = [cid]
    state = {"head": {"branch": "main", "commit_id": cid}, "refs": {"heads": {"main": cid}}}
    path = tmp_path / "single-tip.zip"
    with zipfile.ZipFile(path, "w") as stream:
        stream.writestr("history/state.json", json.dumps(state))
        stream.writestr(f"history/objects/{oid[:2]}/{oid[2:]}.json", json.dumps(obj))
        for entry in (root, tip):
            key = entry["commit_id"]
            stream.writestr(f"history/commits/{key[:2]}/{key[2:]}.json", json.dumps(entry))
    with zipfile.ZipFile(path) as stream:
        if self_reference:
            with pytest.raises(Error, match="Commit content mismatch"):
                manager._verify_history_integrity(stream, stream.namelist())
        else:
            manager._verify_history_integrity(stream, stream.namelist())
