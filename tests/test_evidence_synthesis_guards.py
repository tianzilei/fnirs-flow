import pytest

from fnirs_flow.evidence.automated_gates import ReleaseMetrics, evaluate_automated_gates
from fnirs_flow.evidence.clustering import ClusterEdge, ClusterRelation, conservative_components
from fnirs_flow.evidence.machine_appraisal import AppraisalFactValue as Fact
from fnirs_flow.evidence.machine_appraisal import appraise_facts
from fnirs_flow.evidence.snapshots import AutomatedEvidenceWorkspace
from fnirs_flow.evidence.synthesis import AdmittedEvidence, synthesize


def test_only_hard_identity_evidence_combines_reports():
    def edge(left, right, hard=True, rel=ClusterRelation.SAME):
        return ClusterEdge(
            left_report_id=left, right_report_id=right, relation=rel, hard_rule=hard, rule_id="rule", rule_version="1"
        )

    links = (
        edge("a", "b"),
        edge("a", "c"),
        edge("b", "c"),
        edge("b", "d", False),
        edge("d", "c", True, ClusterRelation.DISTINCT),
        edge("e", "d"),
    )
    assert conservative_components(("d", "b", "a", "c", "b"), links) == (("a", "b", "c"), ("d",))


def test_unanchored_appraisal_does_not_establish_a_fact():
    record = appraise_facts(
        appraisal_id="a",
        object_id="o",
        profile_version="v",
        observed={
            "full_text_available": (Fact.PRESENT, ("claim",), ("line",), "source"),
            "sample_size_explicit": (Fact.PRESENT, (), ("line",), "no_claim"),
        },
    )
    facts = {f.dimension: f for f in record.facts}
    assert facts["full_text_available"].value is Fact.PRESENT
    assert facts["sample_size_explicit"].value is Fact.UNKNOWN
    assert facts["sample_size_explicit"].reason_code == "missing_fact_provenance"
    assert record.score is None


def item(name, direction="supports", **kw):
    row = dict(
        claim_id="claim" + name,
        evidence_id=name,
        component_id=name,
        direction=direction,
        precise=True,
        appraisal_complete=True,
    )
    return AdmittedEvidence(**{**row, **kw})


def summary(*items):
    return synthesize(synthesis_id="s", snapshot_id="r", policy_version="2", evidence=items)


@pytest.mark.parametrize("direction,expected", [("supports", "supported"), ("discourages", "discouraged")])
def test_decision_requires_two_independent_components(direction, expected):
    a, b = item("a", direction), item("b", direction)
    assert summary(a, a).status.value == "insufficient"
    result = summary(b, a, a)
    assert result.status.value == expected and result.direction_counts == {direction: 2}
    assert summary(a, item("c", direction, precise=False)).status.value == "insufficient"
    assert summary(item("a"), item("b", "discourages")).status.value == "conflicting"
    inactive = summary(item("a", source_status="retracted"), item("b", "mixed"))
    assert inactive.status.value == "unverified" and set(inactive.excluded_evidence) == {"a", "b"}


@pytest.mark.parametrize("conflict", [{"claim_id": "claima"}, {"evidence_id": "a"}, {"component_id": " "}])
def test_single_claim_or_missing_identity_cannot_supply_independent_replication(conflict):
    with pytest.raises(ValueError):
        summary(item("a"), item("b", **conflict))


def test_component_quality_must_not_depend_on_an_arbitrary_identifier():
    for weak in ("0", "z"):
        report = summary(item("a"), item("b"), item(weak, component_id="a", precise=False))
        assert report.status.value == "insufficient"


def test_release_gate_needs_observations_in_addition_to_accuracy():
    values = dict.fromkeys(ReleaseMetrics.model_fields, 1)
    values.update(
        hard_exclusion_false_accepts=0,
        adversarial_false_best=0,
        repeatability_failures=0,
        unsupported_claim_admission_rate=0,
    )

    def gate(slot="filtering_slot", drift=False, **kw):
        return evaluate_automated_gates(
            ReleaseMetrics(**{**values, **kw}), slot_id=slot, independent_fnirs_benchmark=True, distribution_drift=drift
        )

    assert gate().passed
    rejected = gate("other", True)
    assert set(rejected.reason_codes) == {"slot_outside_v2_release_scope", "distribution_drift_detected"}
    assert not gate(corpus_processed_coverage=0, claim_extraction_coverage=0, admission_coverage=0).passed


def test_workspace_migration_and_atomic_version_checks(tmp_path):
    path = tmp_path / "workspace.db"
    w = AutomatedEvidenceWorkspace(path)
    request = dict(run_id="r", stage="admit", idempotency_key="same", payload={}, provenance={})
    w.start_run(**request)
    with w.transaction() as db:
        db.execute("UPDATE runs SET idempotency_key = 'same'")
    w = AutomatedEvidenceWorkspace(path)
    assert w.start_run(**dict(request, run_id="other"))["run_id"] == "r"
    pair = dict(operation_type="snapshot", idempotency_key="s")
    with pytest.raises(ValueError, match="not_reserved"):
        w.complete_operation(**pair, result={})
    assert w.reserve_operation(**pair, payload_sha256="a" * 64) is None
    with pytest.raises(ValueError, match="in_progress"):
        w.reserve_operation(**pair, payload_sha256="a" * 64)
    with pytest.raises(KeyError, match="unknown_run"):
        w.add_records_atomic("missing", ())
    entry = dict(object_type="claim", object_id="id", status="pending")
    with pytest.raises(ValueError, match="conflict"):
        w.add_records_atomic("r", (entry, dict(entry, version=1)))
    assert not w.records()
    with pytest.raises(ValueError, match="conflict"):
        w.add_records_atomic("r", (dict(entry, version=True),))


def test_transition_inputs_must_match_the_previous_output(tmp_path):
    w = AutomatedEvidenceWorkspace(tmp_path / "workspace.db")

    def step(start, end, digest, out):
        w.record_transition(
            object_id="id",
            old_state=start,
            new_state=end,
            reason_code="route",
            input_sha256=digest,
            output_sha256=out,
            execution_version="v",
        )

    with pytest.raises(ValueError, match="sha256"):
        step("discovered", "acquired", "invalid", "b" * 64)
    step("discovered", "acquired", "a" * 64, "b" * 64)
    with pytest.raises(ValueError, match="disconnected"):
        step("acquired", "quarantined", "e" * 64, "c" * 64)
    step("acquired", "quarantined", "b" * 64, "d" * 64)
    assert len(w.lineage("id")) == 2
