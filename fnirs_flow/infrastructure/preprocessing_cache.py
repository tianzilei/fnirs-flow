"""Content-addressed storage for deterministic, lossless preprocessing results."""

from __future__ import annotations

import hashlib
import hmac
import importlib.metadata
import json
import logging
import os
import pickle
import stat
import sys
import tempfile
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

import fnirs_flow
from fnirs_flow.infrastructure.filesystem import sha256_file

logger = logging.getLogger(__name__)
T = TypeVar("T")
_FORMAT = 1
OPERATIONS = frozenset({"optical_density", "motion_correction", "filtering", "beer_lambert_law"})
_current_step: ContextVar[CacheStep | None] = ContextVar("preprocessing_cache_step", default=None)


def _signature(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@dataclass(frozen=True)
class SourceFingerprint:
    path: str
    sha256: str
    signature: tuple[int, ...]

    @classmethod
    def read(cls, path: str) -> SourceFingerprint | None:
        try:
            source = Path(path).resolve(strict=True)
            if not source.is_file() or source.suffix.lower() != ".snirf":
                return None
            signature = _signature(source)
            digest = sha256_file(source)
            if signature == _signature(source):
                return cls(str(source), digest, signature)
        except (OSError, ValueError):
            logger.debug("Could not fingerprint preprocessing input", exc_info=True)
        return None

    def unchanged(self) -> bool:
        try:
            return _signature(Path(self.path)) == self.signature
        except OSError:
            return False


@lru_cache(maxsize=1)
def _runtime_identity() -> dict[str, Any]:
    # Include numerical dependencies and the implementation files used in editable installs.
    versions = {}
    for package in ("numpy", "scipy", "h5py", "pywavelets", "scikit-learn"):
        try:
            versions[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            pass
    package_root = Path(__file__).resolve().parents[1]
    code = {
        name: sha256_file(package_root / name)
        for name in (
            "adapters/mne_nirs_adapter.py", "adapters/mne_nirs_preprocessing.py",
            "adapters/mne_nirs_io.py", "execution/builtin_handlers.py", "flow/operation_parameters.py",
        )
    }
    return {
        "fnirs_flow": fnirs_flow.__version__, "code": code, "packages": versions,
        "prefix": sys.prefix, "python": sys.version,
    }


def _private_file(path: Path) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise PermissionError(f"Unsafe preprocessing cache file: {path}")
    return fd


def _secret() -> bytes:
    # The signing key lives outside project data. A project-supplied cache entry
    # must authenticate before it can be deserialized into a backend-native object.
    directory = Path("/tmp") / f"fnirs-flow-cache-auth-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Unsafe preprocessing cache key directory: {directory}")
    key = directory / "key"
    if not key.exists():
        with tempfile.NamedTemporaryFile(dir=directory) as temp:
            temp.write(os.urandom(32))
            temp.flush()
            try:
                os.link(temp.name, key)
            except FileExistsError:
                pass  # Another run published the key first.
    with os.fdopen(_private_file(key), "rb") as stream:
        secret = stream.read(33)
    if len(secret) != 32:
        raise ValueError("Invalid preprocessing cache key")
    return secret


@dataclass
class CacheStep:
    root: Path
    source: SourceFingerprint
    operation: str
    parameters: dict[str, Any]
    upstream: str = ""
    profile: str = "local"
    dependency_profile: str = ""
    threads: int = 1
    key: str = ""
    status: str = "bypass"

    @contextmanager
    def activate(self) -> Iterator[None]:
        token = _current_step.set(self)
        try:
            yield
        finally:
            _current_step.reset(token)

    def provenance(self) -> dict[str, str]:
        record = {"status": self.status}
        if self.key:
            record["key"] = self.key
        return record

    def compute(self, versions: dict[str, str], compute: Callable[[], T]) -> T:
        # Each invocation gets its own receipt, including early bypasses.
        self.key, self.status = "", "bypass"
        if not self.source.unchanged() or not hasattr(os, "O_NOFOLLOW"):
            return compute()
        try:
            if self.root.is_symlink() or self.root.parent.is_symlink():
                raise PermissionError("Preprocessing cache directories must not be symbolic links")
            encoded = json.dumps({
                "format": _FORMAT, "source": [self.source.path, self.source.sha256],
                "upstream": self.upstream, "operation": self.operation, "parameters": self.parameters,
                "backend": "mne_nirs", "versions": versions, "worker_profile": self.profile,
                "dependency_profile": self.dependency_profile,
                "runtime": _runtime_identity(), "threads": self.threads,
            }, sort_keys=True, allow_nan=False).encode()
            secret = _secret()
        except (OSError, TypeError, ValueError):
            logger.debug("Preprocessing cache is unavailable", exc_info=True)
            return compute()

        self.key = hashlib.sha256(encoded).hexdigest()
        self.status = "miss"
        path = self.root / f"{self.key}.pkl"
        try:
            with os.fdopen(_private_file(path), "rb") as stream:
                signature = stream.read(32)
                payload = stream.read()
            expected = _authenticate(secret, self.key, payload)
            if hmac.compare_digest(signature, expected) and self.source.unchanged():
                result, messages = pickle.loads(payload)
                self.status = "hit"
            else:
                logger.debug("Preprocessing cache entry failed authentication: %s", self.key)
        except FileNotFoundError:
            pass
        except Exception:
            logger.debug("Could not restore preprocessing cache entry", exc_info=True)
        if self.status == "hit":
            _replay_warnings(messages)
            return result  # type: ignore[no-any-return]

        with warnings.catch_warnings(record=True) as caught:
            result = compute()
        messages = [(item.message, item.category, item.filename, item.lineno) for item in caught]
        _replay_warnings(messages)
        if not self.source.unchanged():
            self.key = ""
            self.status = "bypass"
            return result
        try:
            self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
            payload = pickle.dumps((result, messages), protocol=pickle.HIGHEST_PROTOCOL)
            signature = _authenticate(secret, self.key, payload)
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
                temp = Path(stream.name)
                try:
                    stream.write(signature)
                    stream.write(payload)
                    stream.close()
                    os.replace(temp, path)
                finally:
                    temp.unlink(missing_ok=True)
        except Exception:
            logger.debug("Could not publish preprocessing cache entry", exc_info=True)
        return result


def _replay_warnings(messages: list[Any]) -> None:
    for message, category, filename, lineno in messages:
        warnings.warn_explicit(message, category, filename, lineno)


def _authenticate(secret: bytes, key: str, payload: bytes) -> bytes:
    digest = hmac.new(secret, key.encode(), "sha256")
    digest.update(payload)
    return digest.digest()


def cached_signal(versions: dict[str, str], compute: Callable[[], T]) -> T:
    step = _current_step.get()
    return compute() if step is None else step.compute(versions, compute)
