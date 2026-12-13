"""Scientific input and output contracts for processed signal workflows."""

from types import SimpleNamespace

import numpy as np

from fnirs_flow.adapters.analyzir_import import parse_analyzir_r_script
from fnirs_flow.adapters.homer3_import import parse_homer3_process_func
from fnirs_flow.execution.processed_hb_designs import compile_record_designs
from fnirs_flow.processed_hb.derivatives import _write
from fnirs_flow.processed_hb.manifest import build_processed_hb_manifest
from fnirs_flow.processed_hb.windows import FrozenWindow, extract_processed_hb_channel_window_features


def test_interchange_keeps_both_wavelength_factors(tmp_path):
    script = tmp_path / "config.R"
    script.write_text("data <- hmrR_OD2Conc(data, DPF=c(6.0,5.5))\n")
    homer = parse_homer3_process_func([dict(func="hmrR_OD2Conc", params=dict(DPF=[6.0, 5.5]))])
    for result in [homer, parse_analyzir_r_script(script)]:
        assert result.atoms[0]["config"]["parameters"]["ppf"] == [6.0, 5.5]


def test_integral_only_spans_adjacent_unmasked_samples():
    times = np.arange(10.0)
    signal = SimpleNamespace(time_s=times, hbo=np.ones((10, 1)), hbr=np.ones((10, 1)), channel_names=["C"])
    rows = extract_processed_hb_channel_window_features(
        signal,
        [dict(window_id="W", channel_id="C", qc_status="pass")],
        [FrozenWindow("W", 0.0, 10.0)],
        artifact_mask=times == 5,
        feature_names=["auc_abs_signal"],
    )
    assert rows[0]["feature_value"] == (4 - 0) + (9 - 6)


def test_only_eligible_probes_can_claim_an_identity(tmp_path):
    for suffix in ["RE.TXT", "RE.csv", "OP.TXT"]:
        (tmp_path / f"sub-01_ses-01_{suffix}").write_text("synthetic")
    rows = build_processed_hb_manifest(tmp_path, fail_on_error=False)
    assert {r["probe_role"]: r["status"] for r in rows} == {"operator_op": "excluded", "subject_re": "available"}


def test_gzip_feature_bytes_are_deterministic(tmp_path):
    def write(name):
        return _write(tmp_path / name, [dict(feature=3.0)]).read_bytes()

    assert write("a.csv.gz") == write("b.csv.gz")
    assert write("c.csv.gz")[4:8] == bytes(4)


def test_duplicate_conditions_and_missing_events_are_distinguishable():
    events = [SimpleNamespace(onset=i, duration=2.0, trial_type="A", event_eligible=True) for i in (10.0, 70.0)]
    for selected, reason in [(events, "INVALID_CONDITION_LABELS"), ([], "INSUFFICIENT_EVENTS")]:
        exclusions = []
        compile_record_designs(
            np.arange(0, 150, 0.5),
            selected,
            ("glm_conditions_canonical_td_v1",),
            {"design_gates": {}},
            exclusions.append,
        )
        assert exclusions[0]["reason_code"] == reason
