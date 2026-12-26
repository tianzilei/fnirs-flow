"""Regression checks for the repository pytest entry, independent of local paths."""

import json
from types import SimpleNamespace

import pytest

from tests import conftest, full_suite


@pytest.mark.parametrize("args", [("tests",), ("-k", "group"), ("--collect-only",)])
def test_explicit_pytest_selection_is_not_replaced(args):
    config = SimpleNamespace(invocation_params=SimpleNamespace(args=args))
    assert conftest.pytest_cmdline_main(config) is None


def test_bare_command_dispatches_once(monkeypatch):
    config = SimpleNamespace(invocation_params=SimpleNamespace(args=()))
    monkeypatch.chdir(full_suite.ROOT)
    monkeypatch.setattr(full_suite, "run_complete", lambda selected: selected)
    assert conftest.pytest_cmdline_main(config) is config


def test_environment_never_carries_over_previous_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(full_suite, "ROOT", tmp_path)
    monkeypatch.setenv("COVERAGE_RCFILE", "another.ini")
    monkeypatch.setenv("COVERAGE_PROCESS_START", "another.ini")
    monkeypatch.setenv("FNIRS_CEDALION_PYTHON", "override")
    (tmp_path / ".env.pytest.json").write_text(json.dumps({"FNIRS_CEDALION_PYTHON": "local"}))
    settings = full_suite._environment()
    assert settings["FNIRS_CEDALION_PYTHON"] == "override"
    assert not {"COVERAGE_RCFILE", "COVERAGE_PROCESS_START"}.intersection(settings)
    assert settings["FNIRS_REQUIRE_REAL_DATA"] == "1"


@pytest.mark.parametrize("content", ["{", "null", '{"PYTHONPATH":"foreign"}', '{"FNIRS_CEDALION_PYTHON":false}'])
def test_reject_invalid_local_settings(tmp_path, monkeypatch, content):
    monkeypatch.setattr(full_suite, "ROOT", tmp_path)
    (tmp_path / ".env.pytest.json").write_text(content)
    with pytest.raises(pytest.UsageError):
        full_suite._environment()


def test_all_partitioned_modules_have_one_owner():
    parts = full_suite._partitions()
    delegated = parts["cedalion"] + parts["spm"]
    assert len(set(delegated)) == len(delegated)
    assert set(parts["main"]) == {"--ignore=" + path for path in delegated}
    assert all((full_suite.ROOT / path).is_file() for path in delegated)
