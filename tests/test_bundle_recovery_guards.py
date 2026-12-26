"""Verify the exact project, graph and bytes before replacing an existing result."""

import json
import shutil
import zipfile
from hashlib import sha256

import pytest

from fnirs_flow.infrastructure import project_bundle as b
from fnirs_flow.infrastructure.project_store import ProjectStore
from tests.test_bundle_result_integrity import archive


@pytest.fixture
def manager(tmp_path):
    return b.ProjectBundleManager(tmp_path / "store", retained_versions=-1)


def fileset(manager, extra, version=b.BUNDLE_SCHEMA_VERSION):
    files = {"project.json": b'{"id":"demo","name":"trial"}', **extra}
    path = manager.bundle_path("demo")
    header = dict(
        project_id="demo",
        schema_version=version,
        revision=1,
        files={k: dict(sha256=sha256(v).hexdigest(), size=len(v)) for k, v in files.items()},
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(b.BUNDLE_MANIFEST, json.dumps(header))
        for k, v in files.items():
            z.writestr(k, v)
    return path


def workspace(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "project.json").write_text('{"id":"demo"}')
    return root


@pytest.mark.parametrize("selective", [False, True])
def test_size_is_an_integer_contract(manager, selective):
    def damaged(header):
        header["files"]["project.json"]["size"] += 0.9
        return header

    path = archive(manager, change=damaged)
    with pytest.raises(b.ProjectBundleError, match="Size"):
        manager.read_project_metadata("demo") if selective else manager.verify(path)


@pytest.mark.parametrize(
    "extra,message",
    [
        ({"outputs/stats.json": b'{"source":"/Users/analyst/input.csv"}'}, "absolute path"),
        ({"results.bin": b"untracked"}, "Untrackable"),
        ({"project.json": b'{"id":"other"}'}, "identity"),
    ],
)
def test_verified_payload_constraints(manager, extra, message):
    with pytest.raises(b.ProjectBundleError, match=message):
        manager.verify(fileset(manager, extra))


@pytest.mark.parametrize("kind", ["detached", "branch", "commit", "object", "malformed"])
def test_repackaging_does_not_validate_tampered_history(manager, kind):
    store = ProjectStore(manager.base_dir)
    pid = store.create("study").id
    root = store.initialize_design_history(pid)
    with zipfile.ZipFile(manager.bundle_path(pid)) as z:
        data = {name: z.read(name) for name in z.namelist() if name.startswith("history/")}
    state = json.loads(data["history/state.json"])
    key = next(k for k in data if k.startswith("history/commits/"))
    if kind == "detached":
        state.update(head=dict(commit_id=root, mode="detached", branch=None), refs={"heads": {}})
        data[key] = b'{"parents":["1234"]}'
    elif kind == "branch":
        state["head"]["branch"] = "missing"
    elif kind == "object":
        data[next(k for k in data if k.startswith("history/objects/"))] = b'{"flow":{"wrong":true}}'
    elif kind == "commit":
        data[key] = json.dumps(dict(json.loads(data[key]), message="wrong")).encode()
    else:
        state = []
    data["history/state.json"] = json.dumps(state).encode()
    with pytest.raises(b.ProjectBundleError):
        manager.verify(fileset(manager, data))


def test_migration_preserves_both_inputs_and_reports(manager):
    fileset(
        manager,
        {"outputs/good.json": b"{}", "raw.bin": b"new", "legacy/raw.bin": b"old", "legacy/MIGRATION.json": b"{}"},
        "1.0.0",
    )
    result = manager.migrate_legacy_bundle("demo")
    assert result["report_path"].endswith("migration-MIGRATION.json")
    with zipfile.ZipFile(manager.bundle_path("demo")) as z:
        assert z.read("legacy/preserved-raw.bin") == b"new"
        assert z.read("legacy/raw.bin") == b"old"
        assert z.read("outputs/good.json") == b"{}"
    with pytest.raises(b.ProjectBundleError, match="1.0.0"):
        manager.migrate_legacy_bundle("demo")
    manager._ensure_lossless_legacy_upgrade({"schema_version": "1.0.0", "files": {"project.json": {}}}, "edit")


def test_legacy_folder_cannot_override_newer_bundle(manager):
    path = archive(manager)
    before = path.read_bytes()
    legacy = workspace(manager.base_dir / "demo")
    assert manager.migrate_legacy_directories() == []
    assert legacy.is_dir() and path.read_bytes() == before


def test_legacy_copy_never_merges_stale_analysis(manager):
    legacy = workspace(manager.base_dir / "demo")
    stale = manager.base_dir / ".staging/demo-migration/outputs"
    stale.mkdir(parents=True)
    (stale / "old.json").write_text("{}")
    assert manager.migrate_legacy_directories() == ["demo"]
    assert not legacy.exists()
    assert manager.read_committed_json("demo", "outputs/old.json") is None


def test_failed_legacy_folder_is_retained(manager):
    legacy = workspace(manager.base_dir / "demo")
    (legacy / "project.json").write_text("{")
    assert manager.migrate_legacy_directories() == [] and legacy.is_dir()
    (legacy / "._meta.json").write_text('{"local_root":"/Users/name"}')
    manager._portableize_legacy_staging(legacy)
    assert "local_root" in (legacy / "._meta.json").read_text()


@pytest.mark.parametrize("staged", [True, False])
@pytest.mark.parametrize("bound", ["MAX_BUNDLE_BYTES", "MAX_COMPRESSION_RATIO", "MAX_BUNDLE_FILES"])
def test_capacity_failure_never_commits(manager, tmp_path, staged, bound, monkeypatch):
    root = workspace(tmp_path / "stage" if staged else manager.workspace_path("demo"))
    monkeypatch.setattr(b, bound, 0)
    with pytest.raises(b.ProjectBundleError):
        if staged:
            manager.save_from_staging("demo", root, reason="edit")
        else:
            manager.save("demo", reason="edit")
    assert (root / "project.json").is_file() and not manager.bundle_path("demo").exists()


def test_corrupt_bundle_cannot_be_silently_superseded(manager, tmp_path):
    path = manager.bundle_path("demo")
    path.write_bytes(b"broken")
    with pytest.raises(b.ProjectBundleError):
        manager.save_from_staging("demo", workspace(tmp_path / "stage"), reason="edit")
    assert path.read_bytes() == b"broken"


def test_first_publish_rollback_without_prior_workspace(manager, tmp_path, monkeypatch):
    stage = workspace(tmp_path / "stage")

    def fail(*a):
        raise OSError("full")

    monkeypatch.setattr(b.os, "replace", fail)
    with pytest.raises(OSError, match="full"):
        manager.save_from_staging("demo", stage, reason="edit")
    assert stage.is_dir() and not manager.workspace_path("demo").exists()


def test_current_revision_beats_stale_duplicates_and_labels(manager):
    path = archive(manager)
    folder = manager.version_root / "demo"
    folder.mkdir()
    shutil.copy2(path, folder / path.name)
    for entry in [{"saved_at": "old", "label": "ignore"}, {"saved_at": "", "label": 22}]:
        manager._revision_label_path("demo", 1).write_text(json.dumps(entry))
        result = manager.list_versions("demo")
        assert len(result) == 1 and result[0]["current"] and result[0]["label"] is None
    manager._retain_previous("demo", path, {"revision": 0})
    assert not manager._highest_retained_revision("demo")


def test_workspace_scan_rejects_links_and_skips_machine_files(manager):
    root = workspace(manager.workspace_path("demo"))
    (root / ".git").mkdir()
    (root / "._temp").touch()
    assert list(manager._iter_bundle_files(root)) == [root / "project.json"]
    (root / "link").symlink_to(root / "project.json")
    with pytest.raises(b.ProjectBundleError, match="symbolic link"):
        list(manager._iter_bundle_files(root))


def test_extraction_cleanup_failure_never_returns_mixed_results(manager, tmp_path, monkeypatch):
    path = archive(manager)
    target = workspace(tmp_path / "target")
    (target / "old.csv").touch()

    def failed_clear(folder, ignore_errors=False):
        if not ignore_errors:
            raise PermissionError("busy")

    monkeypatch.setattr(b.shutil, "rmtree", failed_clear)
    with pytest.raises((PermissionError, b.ProjectBundleError)):
        manager._extract_verified_to(path, "demo", target)
    assert "original" not in (target / "project.json").read_text()


def test_preserve_untrackable_recordings_on_legacy_import(manager):
    folder = workspace(manager.base_dir / "demo")
    (folder / "trial.snirf").write_bytes(b"source")
    assert not manager.migrate_legacy_directories()
    assert (folder / "trial.snirf").read_bytes() == b"source"
    assert not manager.bundle_path("demo").exists()


def test_malformed_revision_never_rounded_to_current(manager):
    archive(manager, change=lambda h: dict(h, revision=1.5))
    assert manager.read_current_revision("demo") == 0


def test_detached_head_can_be_the_only_reference(manager):
    store = ProjectStore(manager.base_dir)
    pid = store.create("study").id
    root = store.initialize_design_history(pid)
    with zipfile.ZipFile(manager.bundle_path(pid)) as z:
        data = {name: z.read(name) for name in z.namelist() if name.startswith("history/")}
    data["history/state.json"] = json.dumps({"head": {"commit_id": root, "mode": "detached", "branch": None}}).encode()
    assert manager.verify(fileset(manager, data))["project_id"] == "demo"
