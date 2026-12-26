"""Two concurrent first requests must share one job manager per project store."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest

from fnirs_flow.api import app as api


@pytest.mark.parametrize("workers", [2, 8])
def test_first_requests_share_the_same_manager(tmp_path, monkeypatch, workers):
    store = api.ProjectStore(tmp_path / "store")
    monkeypatch.setattr(api, "_store", store)
    monkeypatch.setattr(api, "_job_manager", None)
    ready = Barrier(workers, timeout=30)
    mutex = Lock()

    class ContendedLock:
        """Hold every caller at lock entry until they all need initialization."""

        def __enter__(self):
            ready.wait()
            mutex.acquire()

        def __exit__(self, *exc):
            mutex.release()

    monkeypatch.setattr(api, "_job_manager_lock", ContendedLock())
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            requests = [pool.submit(api.get_job_manager) for _ in range(workers)]
            managers = [request.result(timeout=45) for request in requests]
        assert managers[0].store is store
        assert all(manager is managers[0] for manager in managers)
        assert api.get_job_manager() is managers[0]
    finally:
        if api._job_manager is not None:
            api._job_manager.shutdown()
