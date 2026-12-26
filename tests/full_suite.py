"""Run the checkout's complete pytest suite in its two compatible Python environments."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[1]


def pytest_addoption(parser):
    parser.addoption("--fnirs-full", metavar="NEW_DIRECTORY", help="Run all backend suites and verify branch coverage")


def _environment():
    # Local machine paths never belong in the release manifest.
    local = ROOT / ".env.pytest.json"
    settings = {}
    if local.is_file():
        try:
            settings = json.loads(local.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise pytest.UsageError(f"Invalid {local}: {exc}") from exc
        if not isinstance(settings, dict) or not all(
            key.startswith("FNIRS_") and isinstance(value, str) and value for key, value in settings.items()
        ):
            raise pytest.UsageError(f"{local} must map FNIRS_ names to non-empty strings")
    env = {**settings, **os.environ}
    if not env.get("FNIRS_CEDALION_PYTHON"):
        raise pytest.UsageError("Configure FNIRS_CEDALION_PYTHON in .env.pytest.json. See docs/README.md.")
    for key in ("COVERAGE_RCFILE", "COVERAGE_PROCESS_START", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    env.update(
        FNIRS_REQUIRE_REAL_DATA="1",
        FNIRS_CEDALION_REFERENCES="1",
        FNIRS_SPM_DCM_REPLAY="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        VECLIB_MAXIMUM_THREADS="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def _partitions():
    tests = Path("tests")
    cedalion = sorted(
        [
            *tests.glob("test_cedalion*.py"),
            *tests.glob("integration/test_cedalion*.py"),
            tests / "test_atom_agi_cedalion.py",
        ]
    )
    spm = [tests / "test_atom_agi_spm_inference.py"]
    return {
        "main": ["--ignore=" + str(path) for path in cedalion + spm],
        "cedalion": [str(path) for path in cedalion],
        "spm": [str(path) for path in spm],
    }


def _backend(settings, name):
    prefix = "FNIRS_CEDALION" if name == "cedalion" else "FNIRS_MAIN"
    python = settings.get(prefix + "_PYTHON", sys.executable)
    packages = settings.get(prefix + "_PYTHONPATH", "")
    env = dict(settings, PYTHONPATH=os.pathsep.join(filter(None, [str(ROOT), packages])))
    return python, env


def _run(out, name, args, settings):
    python, env = _backend(settings, name)
    env["COVERAGE_FILE"] = str(out / (".coverage." + name))
    if name == "spm":
        env.setdefault("FNIRS_SPM_DCM_EVIDENCE", str(out / "dcm.json"))
    report = out / (name + ".xml")
    command = [
        python,
        "-m",
        "coverage",
        "run",
        "--rcfile=pyproject.toml",
        "-m",
        "pytest",
        "-W",
        "error",
        "-p",
        "no:cacheprovider",
        "-rsf",
        "--junitxml=" + str(report),
        *args,
    ]
    log = out / (name + ".log")
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(command, env=env, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise pytest.UsageError(f"{name} exited with {result.returncode}. See {log}")
    cases = list(ElementTree.parse(report).iter("testcase"))
    if not cases or any(case.find(tag) is not None for case in cases for tag in ("skipped", "failure", "error")):
        raise pytest.UsageError(f"Incomplete {name} tests. See {report}")
    print(f"{name} passed {len(cases)} tests", flush=True)
    return [(case.get("classname"), case.get("name")) for case in cases]


def _coverage(out, groups, settings):
    # The launching Python only needs pytest. Count with the same Python that measured the main job.
    python, env = _backend(settings, "main")
    # The report command auto-discovers and consumes files sharing its prefix.
    # Use a distinct basename so only explicitly listed databases contribute.
    env["COVERAGE_FILE"] = str(out / "combined.db")
    path = out / "coverage.json"
    databases = [str(out / (".coverage." + name)) for name in groups]
    for args in (["combine", "--keep", *databases], ["json", "-o", str(path)]):
        subprocess.run([python, "-W", "error", "-m", "coverage", *args], cwd=ROOT, env=env, check=True)
    data = json.loads(path.read_text())
    expected = {p.as_posix() for p in Path("fnirs_flow").rglob("*.py") if not p.name.startswith("._")}
    if set(data["files"]) != expected or not data["meta"]["branch_coverage"]:
        raise pytest.UsageError("Coverage must include all package modules and branches")
    return data["totals"]


def run_complete(config, directory=None):
    if Path.cwd().resolve() != ROOT:
        raise pytest.UsageError("Run the complete suite at the project root")
    if config.option.collectonly or config.option.keyword or config.option.markexpr or config.args != ["tests"]:
        raise pytest.UsageError("The complete suite cannot use test selectors")
    settings = _environment()
    if directory:
        out = Path(directory).resolve()
        out.mkdir(parents=True, exist_ok=False)
    else:
        parent = ROOT / "outputs" / "pytest"
        parent.mkdir(parents=True, exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    print(f"Writing pytest results to {out}", flush=True)
    groups = _partitions()
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        pending = [pool.submit(_run, out, name, args, settings) for name, args in groups.items()]
        cases = [case for job in pending for case in job.result()]
    if len(cases) != len(set(cases)):
        raise pytest.UsageError("Duplicate test IDs across backend suites")
    totals = _coverage(out, groups, settings)
    print(
        f"{len(cases)} passed, {totals['covered_lines']}/{totals['num_statements']} statements, "
        f"{totals['covered_branches']}/{totals['num_branches']} branches, "
        f"{totals['missing_lines']} uncovered statements, {totals['missing_branches']} uncovered branches",
        flush=True,
    )
    return int(bool(totals["missing_lines"] or totals["missing_branches"]))


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """Keep the original explicit output-directory option available."""
    directory = config.getoption("fnirs_full")
    return run_complete(config, directory) if directory else None
