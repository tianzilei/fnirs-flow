"""Validate the chosen task design, recording inputs and latest result files."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fnirs_flow.ai import openai_compatible
from fnirs_flow.ai.draft_generator import generate_draft_flow
from fnirs_flow.api import app as api
from fnirs_flow.api.routers import ai, discovery, results
from fnirs_flow.application import task_events
from tests.test_api_export import setup_store as setup_store


def test_absent_project_resources():
    client = TestClient(api.app)
    base = "/api/projects/missing/"
    assert client.get("/api/example-flows/unknown").status_code == 404
    for path in [
        "ai/task-events",
        "task-events",
        "ai/draft",
        "raw-recordings",
        "data-folders",
        "discover-data",
        "data-workspace",
        "results/unknown",
        "results/channel",
    ]:
        response = client.get(base + path)
        assert response.status_code == 404, (path, response.text)
    provider = dict(provider_id="fake", model="test")
    for path, body in [
        ("ai/draft-flow", dict(scenario="task")),
        ("ai/confirm-draft", dict(draft_id="a")),
        ("ai/validate-draft", {}),
        ("ai/review-saved-flow", {}),
        ("ai/participant-mapping", dict(**provider, path="info", grouping_intent="test", allow_header_sharing=True)),
        ("ai/atom-parameters", dict(**provider, template_id="a", current_values={})),
        ("participant-table", dict(path="info")),
        ("discover-data?dataset_id=d", {}),
        ("atom-templates/test", dict(content="pass")),
    ]:
        response = client.post(base + path, json=body, headers={"If-Match": '"before"'})
        assert response.status_code == 404, (path, response.text)
    assert client.delete(base + "ai/draft?draft_id=none").status_code == 404
    reply = client.post(
        base + "atom-templates/test", json=dict(content="pass"), headers={"Content-Type": "application/atom+json"}
    )
    assert reply.status_code == 415


def test_project_data_failures(tmp_path, monkeypatch):
    store = api.get_store()
    client = TestClient(api.app)
    pid = store.create("Project", data_root=str(tmp_path)).id
    base = f"/api/projects/{pid}/"
    assert client.get(base + "task-events").json()["recordings"] == 0
    for reason, status, code in [
        ("Missing frozen processed-Hb inputs", 404, "DATA_FILES_MISSING"),
        ("bad path", 422, "INVALID_DATA_PATH"),
    ]:
        monkeypatch.setattr(
            discovery, "_service", lambda: SimpleNamespace(discover=Mock(side_effect=ValueError(reason)))
        )
        response = client.post(base + "discover-data?dataset_id=d")
        assert response.status_code == status and response.json()["detail"]["code"] == code
    (tmp_path / "participants.tsv").touch()
    monkeypatch.setattr(discovery, "import_project_participant_table", lambda *a, **kw: None)
    assert client.post(base + "participant-table", json=dict(path="participants.tsv")).status_code == 404
    data = dict(dataset_id="d", subject_session_runs=[dict(relative_path=s) for s in ["sub-1.snirf", "events.tsv"]])
    monkeypatch.setattr(discovery, "load_data_manifest", lambda _: data)
    assert client.get(base + "raw-recordings").json() == ["sub-1.snirf"]
    monkeypatch.setattr(discovery, "_store", lambda: store)
    with pytest.raises(HTTPException) as unbound:
        discovery._raw_recording_source(pid, "sub-1.snirf")
    assert unbound.value.status_code == 409


def test_failed_model_must_not_be_reported_as_a_template_success(monkeypatch):
    monkeypatch.setattr(openai_compatible, "generate_openai_compatible_flow", lambda **kwargs: dict(flow=None))
    with pytest.raises(HTTPException) as error:
        ai._draft_generation_inputs({}, dict(mode="openai-compatible"))
    assert error.value.status_code == 502


def test_invalid_pending_draft_and_reviewer(monkeypatch):
    client = TestClient(api.app)
    store = api.get_store()
    pid = store.create("Study").id
    base = f"/api/projects/{pid}/ai/"
    assert client.delete(base + "draft?draft_id=gone").status_code == 404
    version = store.get_draft_source(pid)[1]
    assert client.post(base + "review-saved-flow", headers={"If-Match": f'"{version}"'}).status_code == 422
    with monkeypatch.context() as m:
        m.setattr(store, "save_draft", lambda *a, **kw: False)
        with pytest.raises(HTTPException) as gone:
            ai._save_pending_draft(store, pid, generate_draft_flow("task", conditions=["A", "B"]), version, 1)
        assert gone.value.status_code == 404
    with monkeypatch.context() as m:
        m.setattr(store, "confirm_draft", lambda pid, review: review({}))
        assert (
            client.post(base + "confirm-draft", json=dict(draft_id="x")).json()["detail"]["code"] == "AI_DRAFT_INVALID"
        )
    assert client.post(base + "draft-flow", json=dict(scenario="task", conditions=["A", "B"])).status_code == 200
    draft = client.get(base + "draft").json()["draft"]
    body = dict(
        draft_id=draft["flow_id"],
        confirmed_by=" ",
        confirmed_parameters=draft["metadata"]["ai_generation"]["requires_user_confirmation"],
    )
    response = client.post(base + "confirm-draft", json=body)
    assert response.status_code == 422 and response.json()["detail"]["code"] == "AI_CONFIRMATIONS_INCOMPLETE"
    report = ai.validate_flow(draft)
    report.errors.append("model mismatch")
    monkeypatch.setattr(ai, "validate_flow", lambda _: report)
    assert "model mismatch" in client.post(base + "validate-draft").json()["errors"]


@pytest.mark.parametrize("operation", ["build_design_matrix", "design_matrix"])
def test_event_coverage_respects_design_alias_and_exclusions(monkeypatch, operation):
    draft = dict(
        flow_atoms=[
            dict(operation="study_design", config={"conditions": ["tap", {"name": "rest"}]}),
            dict(operation=operation),
        ],
        study_design=dict(excluded_event_conditions=["ignore"]),
    )
    coverage = SimpleNamespace(recordings=0, labels=[], unreadable_recordings=0)
    monkeypatch.setattr(task_events, "read_task_event_coverage", lambda *_: coverage)
    assert ai._draft_task_event_errors(None, "p", draft) == []
    coverage.recordings = 2
    coverage.unreadable_recordings = 1
    coverage.labels = [
        SimpleNamespace(name=v, recordings=n) for v, n in [("tap", 1), ("rest", 2), ("ignore", 1), ("extra", 1)]
    ]
    errors = ai._draft_task_event_errors(None, "p", draft)
    assert len(errors) == 3 and "extra" in errors[1] and "tap" in errors[2] and "ignore" not in str(errors)
    coverage.unreadable_recordings = 0
    coverage.labels = coverage.labels[:2]
    coverage.labels[0].recordings = 2
    assert ai._draft_task_event_errors(None, "p", draft) == []


def test_results_prefer_run_outputs_and_bound_large_previews(tmp_path, monkeypatch):
    for base, estimate in [(tmp_path, 3), (tmp_path / "compiled", 9)]:
        group = base / "derivatives" / "group"
        group.mkdir(parents=True)
        (group / "a.json").write_text(json.dumps(dict(estimate=estimate)))
        (group / "a.svg").write_text(f"<svg><title>{estimate}</title></svg>")
        (group / "b.json").write_text("{}")
        (group / "b.svg").write_text("<svg></svg>")

    def load(kind="group"):
        return results._load_project_results(tmp_path, kind, row_limit=1, file_limit=1)

    assert load("methods")["files"] == []
    current = load()
    assert current["files"][0]["data"]["estimate"] == 3
    assert current["truncated"] and current["file_count"] == 2
    assert len(current["figures"]) == 1 and ">3<" in current["figures"][0]["svg"]
    monkeypatch.setattr(results, "MAX_RESULT_FILE_BYTES", 1)
    monkeypatch.setattr(results, "MAX_RESULT_FIGURE_BYTES", 1)
    assert not load()["figures"] and load()["files"][0]["rows_truncated"]


def test_mismatched_formal_job_is_not_read():
    store = Mock()

    def extract(pid, root):
        path = root / "outputs/attempts/attempt/job.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(project_id="other", attempt_id="attempt")))
        return {}

    store.extract_committed_project.side_effect = extract
    with pytest.raises(HTTPException) as failure:
        results._load_formal_results(store, "p", "attempt", "qc", 10, 10)
    assert failure.value.status_code == 404


def test_invalid_numeric_previews_and_ambiguous_columns_are_not_served(tmp_path):
    folder = tmp_path / "derivatives" / "channel"
    folder.mkdir(parents=True)
    (folder / "overflow.json").write_text('{"estimate":1e999}')
    (folder / "duplicate.csv").write_text("beta,beta\n-1,2\n")
    (folder / "short.csv").write_text("beta,t\n42\n")
    (folder / "long.csv").write_text("beta,t\n42,0,3\n")
    (folder / "valid.csv").write_text("beta,t\n-1,2\n")
    result = results._load_project_results(tmp_path, "channel", row_limit=5, file_limit=10)
    assert result["file_count"] == 5 and result["truncated"]
    assert [item["data"] for item in result["files"]] == [[{"beta": "-1", "t": "2"}]]


@pytest.mark.parametrize("declaration", ["atom_type", "project", "matrix", "legacy"])
def test_task_review_uses_the_compiled_event_model(monkeypatch, declaration):
    matrix = {"atom_type": "design_matrix", "config": {}}
    draft = {"flow_atoms": [matrix]}
    design = {"conditions": [" tap ", {"name": "rest"}], "excluded_event_conditions": [" ignore "]}
    if declaration == "project":
        draft["study_design"] = design
    elif declaration == "matrix":
        matrix["config"] = {**design, "conditions": ["tap", "rest"]}
    else:
        draft["flow_atoms"].insert(0, {"atom_type": "study_design", "config": design})
        if declaration == "legacy":
            matrix.update(atom_type="generic", config={"operation": "design_matrix"})
    coverage = SimpleNamespace(
        recordings=2,
        unreadable_recordings=0,
        labels=[SimpleNamespace(name=name, recordings=2) for name in ("tap", "ignore")],
    )
    monkeypatch.setattr(task_events, "read_task_event_coverage", lambda *_: coverage)
    errors = ai._draft_task_event_errors(None, "p", draft)
    assert len(errors) == 1 and "rest" in errors[0] and "tap" not in errors[0]
    coverage.labels.append(SimpleNamespace(name="rest", recordings=2))
    assert ai._draft_task_event_errors(None, "p", draft) == []


@pytest.mark.parametrize("atoms", [[], [{"operation": "study_design"}], [{"operation": "design_matrix"}]])
def test_no_declared_task_model_does_not_require_event_tables(monkeypatch, atoms):
    monkeypatch.setattr(task_events, "read_task_event_coverage", lambda *_: pytest.fail("unexpected event read"))
    assert ai._draft_task_event_errors(None, "p", {"flow_atoms": atoms}) == []


def test_draft_review_prioritizes_project_conditions_and_checks_each_matrix(monkeypatch):
    coverage = SimpleNamespace(recordings=1, unreadable_recordings=0, labels=[SimpleNamespace(name="A", recordings=1)])
    monkeypatch.setattr(task_events, "read_task_event_coverage", lambda *_: coverage)
    matrices = [{"operation": "design_matrix", "config": {"conditions": [name]}} for name in ("A", "B")]
    draft = {"flow_atoms": matrices}
    assert "B" in str(ai._draft_task_event_errors(None, "p", draft))
    draft["flow_atoms"].append({"atom_type": "study_design", "config": {"conditions": ["C"]}})
    assert "C" in str(ai._draft_task_event_errors(None, "p", draft))
    draft["study_design"] = {"conditions": ["A"]}
    assert ai._draft_task_event_errors(None, "p", draft) == []
    draft["data_semantics"] = {"branch": "vendor_processed_hb"}
    coverage.unreadable_recordings = 1
    assert ai._draft_task_event_errors(None, "p", draft) == []
