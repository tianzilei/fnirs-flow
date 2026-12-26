"""Command-line numerical outputs, package lifecycle and safe recovery of interrupted writes."""

import argparse
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
from urllib.error import HTTPError

import numpy as np
import pytest

from fnirs_flow import (
    cli_commands as commands,
)
from fnirs_flow import (
    cli_parser,
    cli_recordings,
)
from fnirs_flow import (
    cli_task as task,
)
from fnirs_flow import (
    cli_transport as transport,
)
from fnirs_flow.adapters import backend_registry
from fnirs_flow.analysis import mixed_model
from fnirs_flow.application import execution_use_cases
from fnirs_flow.exporters.package_exporter import export_package
from fnirs_flow.infrastructure.project_bundle import ProjectBundleManager
from tests.package_inputs import write_package_inputs
from tests.test_bundle_recovery_guards import fileset
from tests.test_vendor_processed_hb import _write


def test_hb_split_retains_requested_channel_and_both_time_limits(tmp_path):
    path = tmp_path / "sample.txt"
    _write(path, channels=2)
    out = tmp_path / "cut.npz"
    assert (
        commands.cmd_split_processed_hb(NS(source=path, output=out, channels="2", start=1.0, end=2.0, format="npz"))
        == 0
    )
    with np.load(out, allow_pickle=False) as doc:
        np.testing.assert_array_equal(doc["time_s"], [1.0, 2.0])
        np.testing.assert_array_equal(doc["hbo"], [[3.0], [4.0]])
        np.testing.assert_array_equal(doc["hbt"], [[7.0], [9.0]])


def test_command_errors_never_report_completion(tmp_path, monkeypatch, capsys):
    registry = Mock()
    registry.list_all.return_value = ["broken"]
    registry.get.side_effect = ImportError("unavailable")
    monkeypatch.setattr(backend_registry, "get_registry", lambda: registry)
    assert commands.cmd_backends(NS()) == 0
    assert "Error getting info" in capsys.readouterr().out
    assert not commands._is_loopback_host("example.org")
    assert commands._packaged_webui_ready()
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    assert commands.cmd_webui(NS()) == 1
    with pytest.raises(argparse.ArgumentTypeError):
        cli_parser._positive_package_mb("1,2")
    out = tmp_path / "result"
    assert (
        commands.cmd_discover(NS(dataset_id="vendor-processed-hb", manifest_root=tmp_path / "missing", outdir=out)) == 1
    )
    assert (
        commands.cmd_generate_draft(
            NS(scenario="missing", name="test", format="snirf", conditions=None, model="template_based")
        )
        == 1
    )
    args = NS(plan_dir=str(tmp_path), outdir=str(out), profile="reproducibility_package")
    for failure in (FileNotFoundError("missing"), RuntimeError("failed")):
        invoke = Mock(side_effect=failure)
        monkeypatch.setattr(execution_use_cases, "execute_compiled_project", invoke)
        assert commands.cmd_run(args) == 1 and invoke.called
    (tmp_path / "plan.json").write_text("{")
    assert commands.cmd_export(args) == 1
    assert not list(out.glob("*.zip"))


@pytest.mark.parametrize("bad", ["{", "null", "[]"])
def test_cmd_run_cannot_accept_an_unreadable_manifest(tmp_path, monkeypatch, bad):
    (tmp_path / "data_manifest.json").write_text(bad)
    invoke = Mock()
    monkeypatch.setattr(execution_use_cases, "execute_compiled_project", invoke)
    assert commands.cmd_run(NS(plan_dir=tmp_path, outdir=tmp_path / "out")) == 1
    invoke.assert_not_called()
    assert commands.cmd_dry_run(NS(plan_dir=tmp_path, outdir=tmp_path / "out")) == 1


def test_cli_package_round_trip_and_legacy_migration(tmp_path):
    source = tmp_path / "study"
    write_package_inputs(source)
    package = export_package(source, tmp_path / "study.zip")
    args = NS(package_path=package, outdir=tmp_path / "imported", data_root=None)
    assert commands.cmd_verify_package(args) == 0
    assert commands.cmd_import_package(args) == 0 and (args.outdir / "import_metadata.json").exists()
    args.package_path = tmp_path / "absent.zip"
    assert commands.cmd_import_package(args) == 1
    assert commands.cmd_relink_data(NS(package_dir=tmp_path / "unknown", data_root=source)) == 1
    store = tmp_path / "store"
    manager = ProjectBundleManager(store)
    fileset(manager, {"legacy.txt": b"old"}, version="1.0.0")
    args = NS(store_dir=store, project_id="demo")
    assert commands.cmd_migrate_legacy_bundle(args) == 0
    assert commands.cmd_migrate_legacy_bundle(args) == 1


def test_singular_mixed_model_does_not_publish_coefficients(tmp_path, monkeypatch, capsys):
    table = tmp_path / "study.tsv"
    table.write_text("id\ty\n01\t2\n")
    out = tmp_path / "result.json"
    monkeypatch.setattr(mixed_model, "fit_mixed_model", Mock(side_effect=np.linalg.LinAlgError("singular")))
    args = NS(
        table=table,
        output=out,
        outcome="y",
        group="id",
        nested=None,
        factor=[],
        covariate=[],
        interaction=[],
        reml=True,
    )
    assert cli_recordings._fit(args) == 1 and not out.exists()
    assert "Singular mixed model" in capsys.readouterr().out


def test_interrupted_writes_do_not_permit_blind_retries(monkeypatch, tmp_path):
    client = NS(timeout=1)
    monkeypatch.setattr(task, "_post_for_recovery", Mock(side_effect=task._WriteOutcomeUnknown("lost")))
    body = {"revision": 3}
    digest = task.guided_write_sha256("trial", "prepare_task", body)
    previous = dict(active=True, revision=4, guided_write_sha256=digest)
    for action, reply, reason in [
        ("prepare_task", [OSError()], "interrupted"),
        ("bind_task_data", [OSError()], "interrupted"),
        ("prepare_task", [None, previous, OSError()], "plan could not be read"),
    ]:
        monkeypatch.setattr(task, "_read_with_retries", Mock(side_effect=reply))
        with pytest.raises(ValueError, match=reason):
            task._setup_write_with_recovery(client, action, "trial", "/", body)
    monkeypatch.setattr(task, "_read_with_retries", Mock(side_effect=OSError()))
    result = task._preflight_bound_records(client, "trial", dict(records=[dict(record_id="r")]), unverified="unknown")
    assert result["preflight_status"] == "unavailable"
    args = NS(action="read_export", output=None, project_id="trial")
    assert task._read_v1(client, args, {}) is None
    monkeypatch.setattr(transport, "_read_http_error", Mock(side_effect=OSError()))
    with pytest.raises(HTTPError) as failed:
        transport._check_write_fallback(HTTPError("/", 405, "", {}, BytesIO()))
    assert failed.value.read() == b""
    output = tmp_path / "receipt.json"
    original = Path.open

    def limited(self, *args, **kwargs):
        stream = original(self, *args, **kwargs)
        stream.write = Mock(side_effect=OSError("full"))
        return stream

    monkeypatch.setattr(Path, "open", limited)
    with pytest.raises(OSError, match="full"):
        transport._write_receipt_file({}, output)
    assert not output.exists()


def test_formal_export_rejects_boolean_counts_and_interrupted_reads(monkeypatch):
    summary = dict(total_runs=1, successful=1, failed=0, failure_ids=[])
    status = dict(
        project_id="trial",
        attempt_id="run",
        snapshot_id="snapshot",
        confirmation_id="accepted",
        status="completed",
        submission_scope="formal:all",
        result=summary,
        status_url="/api/projects/trial/attempts/run",
        next_request=task.run_export_request("trial", "run", guided=False),
    )
    client = NS(timeout=1)
    read = Mock(side_effect=[TimeoutError(), OSError(), HTTPError("/", 404, "", {}, BytesIO())])
    monkeypatch.setattr(task, "_read_with_retries", read)
    monkeypatch.setattr(task, "_read_http_error", Mock(side_effect=OSError()))
    for expected in ["timed_out", "unavailable", "unavailable"]:
        assert task._export_after_status(client, "trial", status, lookup_only=True)["export_status"] == expected
    monkeypatch.setattr(task, "_read_with_retries", Mock(return_value=None))
    for counts in ({"successful": True}, {"failed": False}, {"successful": 1.0}):
        invalid = dict(status, result={**summary, **counts})
        assert task._export_after_status(client, "trial", invalid, lookup_only=True) == {"export_status": "unverified"}
