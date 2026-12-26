"""Test attribution and completeness checks on synthetic result exports."""

import json
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest

from fnirs_flow.execution import project_data_export as e


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("edges", "INPUT_REQUIRED"),
        ("type", "INPUT_TYPE_MISMATCH"),
        ("failed", "INCOMPLETE_RUNS"),
        ("scope", "INPUT_TYPE_MISMATCH"),
        ("receipt", "SOURCE_UNAVAILABLE"),
        ("checksum", "SOURCE_UNAVAILABLE"),
        ("attribution", "ARTIFACT_AMBIGUOUS"),
    ],
)
def test_incomplete_group(tmp_path, bad, reason):
    artifact = dict(
        artifact_id="id",
        uri="project://outputs/derivatives/group_summary.csv",
        checksum="1" * 64,
        type="GroupSummaryTable",
        atom_id="g",
        relative_path="group_summary.csv",
        source_atom_ids=["g"],
    )
    if bad == "checksum":
        del artifact["checksum"]
    if bad == "attribution":
        artifact["source_atom_ids"] = []
    group = NS(atom_id="g", status="completed", artifacts=[artifact])
    dag = dict(
        atoms=[
            dict(atom_id="g", operation="group_summary", execution_scope="project" if bad == "scope" else "group"),
            dict(
                atom_id="x",
                operation="data_export",
                execution_scope="project",
                parameters=dict(artifact_type="group_summary_csv"),
            ),
        ],
        edges=[]
        if bad == "edges"
        else [
            dict(
                source="g",
                target="x",
                target_handle="input_data",
                source_handle="wrong" if bad == "type" else "group_csv",
            )
        ],
    )
    [r] = e.execute_data_exports(
        dag,
        tmp_path,
        "test",
        [NS(status="failed" if bad == "failed" else "completed")],
        [] if bad == "receipt" else [group],
        lambda: None,
    )
    assert r.status == "failed" and r.error_code == "DATA_EXPORT_" + reason
    assert not (tmp_path / "derivatives" / "exports").exists()


@pytest.mark.parametrize("uri", ["project://outputs/missing.csv", "project://outputs/derivatives/missing.csv"])
def test_missing_source(tmp_path, uri):
    with pytest.raises(ValueError, match="SOURCE_INVALID"):
        e._artifact_source(tmp_path, uri)


@pytest.mark.parametrize("failure", ["root", "destination", "file", "changed", "ok"])
def test_immutable_results(tmp_path, failure):
    derivatives = tmp_path / "derivatives"
    derivatives.mkdir()
    f = derivatives / "values.csv"
    f.write_text("HbO,HbR\n1.3,-1.1\n")
    m = dict(
        files=[
            dict(
                name="export.csv",
                source_uri="project://outputs/derivatives/values.csv",
                sha256=sha256(f.read_bytes()).hexdigest(),
            )
        ]
    )
    root = derivatives / "exports"
    dest = root / e.canonical_json_sha256(m)

    def publish():
        return e._publish_export(tmp_path, "atom", m, lambda: None)

    if failure == "root":
        root.symlink_to(tmp_path)
    else:
        root.mkdir()
    if failure == "destination":
        dest.symlink_to(tmp_path)
    if failure in ("root", "destination"):
        with pytest.raises(ValueError, match="DESTINATION_INVALID"):
            publish()
    elif failure == "file":
        dest.write_text("previous")
        with pytest.raises(OSError):
            publish()
        assert dest.read_text() == "previous"
    else:
        assert len(publish()) == 2
        out = dest / "export.csv"
        assert out.read_bytes() == f.read_bytes()
        if failure == "changed":
            out.write_text("changed")
            with pytest.raises(ValueError, match="CHECKSUM_MISMATCH"):
                publish()
        else:
            assert len(publish()) == 2 and json.loads((dest / "manifest.json").read_text()) == m


@pytest.mark.parametrize(
    "op,param,message",
    [
        ("project_report", [], "mapping"),
        ("project_report", {}, "risks"),
        ("unknown", {}, "UNSUPPORTED"),
        ("package_export", dict(package_path="wrong.zip"), "filename"),
    ],
)
def test_project_reports(tmp_path, op, param, message):
    (tmp_path / "risk_register.json").write_text('{"risks":5}')
    dag = dict(atoms=[dict(operation=op, execution_scope="project", parameters=param, atom_id="A")])
    [r] = e.execute_project_report_atoms(dag, tmp_path, tmp_path, "attempt", [], lambda: None)
    assert r.status == "failed" and message in r.error
