"""Archive type, recording identity, portable receipts and cache invalidation."""

import warnings
from hashlib import sha256
from pathlib import Path, PurePosixPath
from uuid import uuid4

import pytest
import scipy.io

from fnirs_flow.infrastructure import (
    matlab,
    uri,
)
from fnirs_flow.infrastructure import (
    portability as portable,
)
from fnirs_flow.infrastructure import (
    preprocessing_cache as cache,
)
from fnirs_flow.infrastructure import (
    recording_annotations as ann,
)
from fnirs_flow.infrastructure import (
    run_archive_store as archives,
)
from fnirs_flow.infrastructure import (
    scientific_paths as scientific,
)
from fnirs_flow.infrastructure.project_data_roots import ProjectDataRootStore
from tests.test_bundle_result_integrity import archive, manager  # noqa: F401


@pytest.fixture
def record(tmp_path):
    path = tmp_path / "raw.snirf"
    path.write_bytes(b"one")
    return path


def test_fingerprint_requires_stable_recording(record, tmp_path, monkeypatch):
    other = tmp_path / "skip.txt"
    other.touch()
    assert cache.SourceFingerprint.read(str(other)) is None

    def read_and_edit(path):
        digest = sha256(path.read_bytes()).hexdigest()
        path.write_bytes(b"longer")
        return digest

    monkeypatch.setattr(cache, "sha256_file", read_and_edit)
    assert cache.SourceFingerprint.read(str(record)) is None


@pytest.mark.skipif(not hasattr(cache.os, "O_NOFOLLOW"), reason="requires the private-file cache")
def test_cache_private_file_contract(tmp_path, monkeypatch):
    # Isolate the cache key from real project and user files.
    monkeypatch.setattr(cache, "Path", lambda v: tmp_path if v == "/tmp" else Path(v))
    assert len(cache._secret()) == 32
    path = next(tmp_path.glob("*/key"))
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError, match="Invalid"):
        cache._secret()
    path.chmod(0o644)
    with pytest.raises(PermissionError, match="Unsafe"):
        cache._secret()
    path.parent.chmod(0o755)
    with pytest.raises(PermissionError, match="directory"):
        cache._secret()


@pytest.mark.skipif(not hasattr(cache.os, "O_NOFOLLOW"), reason="requires the private-file cache")
def test_source_change_clears_previous_hit_and_replays_warning(tmp_path, record, monkeypatch):
    monkeypatch.setattr(cache, "_secret", lambda: bytes(32))
    step = cache.CacheStep(
        tmp_path / "cache", cache.SourceFingerprint.read(str(record)), "filtering", {"method": "fir"}
    )

    def compute():
        warnings.warn("edge effect", RuntimeWarning, stacklevel=1)
        return 12

    with pytest.warns(RuntimeWarning, match="edge effect"):
        assert step.compute({}, compute) == 12
    assert step.status == "miss"
    with pytest.warns(RuntimeWarning, match="edge effect"):
        assert step.compute({}, lambda: 13) == 12
    assert step.status == "hit"
    record.write_bytes(b"second")
    assert step.compute({}, lambda: 42) == 42
    assert step.provenance() == {"status": "bypass"}


def test_replaced_source_or_cache_folder_cannot_publish(tmp_path, record, monkeypatch):
    monkeypatch.setattr(cache, "_secret", lambda: bytes(32))
    folder = tmp_path / "cache"
    cache_step = cache.CacheStep(folder, cache.SourceFingerprint.read(str(record)), "filtering", {})
    folder.symlink_to(tmp_path, target_is_directory=True)
    assert cache_step.compute({}, lambda: 2) == 2
    assert not list(tmp_path.glob("*.pkl"))
    folder.unlink()

    def changed():
        record.write_bytes(b"different")
        return 8

    assert cache_step.compute({}, changed) == 8
    assert cache_step.provenance() == {"status": "bypass"} and not folder.exists()


def test_wrong_bundle_type_never_clears_existing_extraction(manager, tmp_path, monkeypatch):  # noqa: F811
    with pytest.raises(archives.ProjectBundleError, match="digest"):
        archives.archive_path(tmp_path, "x")
    target = tmp_path / "extracted"
    target.mkdir()
    marker = target / "keep"
    marker.write_text("results")
    path = archive(manager, change=lambda h: dict(h, reason="save"))
    digest = sha256(path.read_bytes()).hexdigest()
    archives.archive_path(tmp_path, digest).write_bytes(path.read_bytes())
    with pytest.raises(archives.ProjectBundleError, match="not a run"):
        archives.extract_run_archive(tmp_path, "demo", digest, target)
    monkeypatch.setattr(archives, "MAX_BUNDLE_BYTES", 4)
    with pytest.raises(archives.ProjectBundleError, match="size limit"):
        archives.extract_run_archive(tmp_path, "demo", digest, target)
    assert marker.read_text() == "results"


def test_annotation_retry_is_idempotent_and_scoped(tmp_path):
    path = tmp_path / "notes.db"
    key = uuid4()
    args = (path, "project", "record")
    assert ann.list_recording_annotations(*args) == []
    ann.delete_recording_annotation(*args, key, 1)
    assert not path.exists()
    payload = ann.RecordingAnnotationWrite(channel=2, time_s=0.125, text="motor", version=0)
    original = ann.save_recording_annotation(*args, key, payload)
    assert ann.save_recording_annotation(*args, key, payload) == original
    with pytest.raises(ann.AnnotationConflictError):
        ann.save_recording_annotation(*args, key, payload.model_copy(update={"time_s": 0.25}))
    assert ann.list_recording_annotations(*args) == [original]


def test_uri_names_and_removal(tmp_path):
    ref = uri.ProjectURI("project://data/a.snirf")
    assert {ref: 12}[uri.ProjectURI(str(ref))] == 12 and str(ref) in repr(ref)
    assert uri.resolve_external_data_uri(ref, {}) is None
    store = uri.URIBindingStore(tmp_path)
    store.bind("data", tmp_path)
    store.unbind("data")
    assert not uri.URIBindingStore(tmp_path).has_binding("data")


@pytest.mark.parametrize("content", ['{"bindings":[]}', "not json"])
def test_corrupt_mapping_is_not_silently_overwritten(tmp_path, content):
    path = tmp_path / "uri_bindings.json"
    path.write_text(content)
    store = uri.URIBindingStore(tmp_path)
    assert not store.list_bindings()
    with pytest.raises(ValueError):
        store.bind("new", tmp_path)
    assert path.read_text() == content


@pytest.mark.parametrize("raw", ['{"roots":[]}', "[]", '{"roots":{"id":null}}'])
def test_invalid_machine_root_has_no_location(tmp_path, raw):
    path = tmp_path / "project_data_roots.json"
    path.write_text(raw)
    assert ProjectDataRootStore(tmp_path).get("id") == ""


def test_blank_lines_are_not_path_records():
    assert portable.find_absolute_path_records(Path("x.bin"), content=b"\xff") == []
    assert portable.find_absolute_path_records(Path("x.jsonl"), content=b"\n \n{}\n") == []
    assert portable.portable_json_value(("relative", 2)) == ["relative", 2]
    assert portable.format_archive_portability_error([]) == ""
    assert not portable.is_trackable_bundle_path(PurePosixPath("."))


def test_scientific_alias_exhaustion():
    directory = "derivatives/scientific/one/"
    digest = "a" * 64
    old = directory + "b" * 16 + "-" + digest + "_result.json"
    taken = [directory + name for name in scientific.scientific_filenames(digest)]
    with pytest.raises(ValueError, match="collision"):
        scientific.compact_scientific_paths([old, *taken])


def test_legacy_mat_reader_needs_no_new_scipy_keyword(monkeypatch, tmp_path):
    path = tmp_path / "data.mat"
    scipy.io.savemat(path, {"beta": [1.0, -2.0]})
    reader = scipy.io.loadmat

    def legacy(path):
        return reader(path, squeeze_me=True)

    monkeypatch.setattr(scipy.io, "loadmat", legacy)
    assert matlab.loadmat(path)["beta"].tolist() == [1.0, -2.0]
