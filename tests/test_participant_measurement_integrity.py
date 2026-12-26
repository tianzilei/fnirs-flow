"""Participant eligibility, observation identity and factorial design controls."""

import json
from itertools import product

import numpy as np
import pytest

from fnirs_flow.data import group_analysis as groups
from fnirs_flow.data import participant_tables as tables


def test_decimal_flags_and_exact_integer_metadata_survive_round_trip(tmp_path):
    path = tmp_path / "table.txt"
    path.write_text(
        "participant_id;include;age;flag;wave;score;code\n"
        "sub-01;1.0;20;YES;760;0;9007199254740993\n"
        "sub-02;0.0;;no;;;1\n"
        "sub-03;yes;30;true;850;4;2\n"
        "sub-04;false;;no;;;3\n"
    )
    assert tables.read_participant_table_columns(path)[1] == "include"
    table = tables.read_participant_table(path)
    assert table.rows[0]["code"] == 9007199254740993
    assert table.rows[1]["age"] == ""
    assert tables._infer_type([row["flag"] for row in table.rows]) == "boolean"
    assert tables.project_dpf_inputs(table, wavelength_columns=["wave"])["rows"] == [
        dict(participant_id="sub-01", age_years=20, wave=760),
        dict(participant_id="sub-03", age_years=30, wave=850),
    ]
    assert tables.project_outcome_vector(table, "score")["rows"] == [
        dict(participant_id="sub-01", value=0), dict(participant_id="sub-03", value=4)]
    joined = tables.join_participant_metadata([dict(subject=s) for s in ("01", "02", "03", "04", "05")], table)
    assert joined["excluded_subjects"] == ["sub-02", "sub-04"]
    assert joined["unmatched_results"] == ["sub-05"]
    assert [r["subject"] for r in joined["annotated_rows"]] == ["01", "03", "05"]
    manifest = {"subject_session_runs": [{"subject": s} for s in ("", "01", None, "sub-01")]}
    assert tables.manifest_subject_ids(manifest) == ["sub-01"]
    tables.write_participant_table_artifacts(table, tmp_path)
    assert tables.load_participant_table_from_artifacts(tmp_path).rows == table.rows
    manifest_file = tmp_path / "participant_table_manifest.json"
    payload = json.loads(manifest_file.read_text())
    payload["row_count"] += 1
    manifest_file.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="inputs changed"):
        tables.load_participant_table_from_artifacts(tmp_path)


def test_relink_legacy_participant_requirement(tmp_path):
    (tmp_path / "RELINK_INSTRUCTIONS.json").write_text("{}")
    group = tmp_path / "derivatives" / "group"
    group.mkdir(parents=True)
    (group / "participant_table_manifest.json").write_text('{"participant_input_sha256":"original"}')
    assert tables.participant_requirement(tmp_path) == "original"


@pytest.mark.parametrize("content", ["", "id,,age", "id,age,age"])
def test_header_validation_matches_import(tmp_path, content):
    path = tmp_path / "table.csv"
    path.write_text(content)
    for loader in (tables.read_participant_table_columns, tables.read_participant_table):
        with pytest.raises(ValueError):
            loader(path)


def test_table_limits(tmp_path, monkeypatch):
    path = tmp_path / "table.csv"
    path.write_text("participant_id,include\nsub-01,1")
    for options in (dict(max_columns=1), dict(max_bytes=4)):
        with pytest.raises(ValueError):
            tables.read_participant_table(path, **options)
    with pytest.raises(ValueError):
        tables.read_participant_table_columns(path.with_suffix(".xls"))
    monkeypatch.setattr(tables, "MAX_PARTICIPANT_TABLE_BYTES", 1)
    with pytest.raises(ValueError, match="size limit"):
        tables.read_participant_table_columns(path)


@pytest.mark.parametrize("row", ["sub-01,1,2", "sub-01", "sub-01,1e400", "sub-01,-Inf"])
def test_reject_unaligned_and_nonfinite_input(tmp_path, row):
    path = tmp_path / "table.csv"
    path.write_text(f"participant_id,score\n{row}")
    with pytest.raises(ValueError):
        tables.read_participant_table(path)


def test_participant_joins_cannot_overwrite_duplicates(tmp_path):
    path = tmp_path / "table.csv"
    path.write_text("other,score\na,1\na,2")
    table = tables.read_participant_table(path)
    report = tables.validate_participant_table(table)
    assert not report.is_valid and len(report.errors) == 3
    for key in ("participant_id", "other"):
        table.column_role_map.id_column = key
        with pytest.raises(ValueError, match="participant IDs"):
            tables.join_participant_metadata([{"subject": "a"}], table)


def test_projection_requires_measured_values(tmp_path):
    path = tmp_path / "table.csv"
    path.write_text("participant_id,include,score,age,wave\nsub-01,1,,,0")
    table = tables.read_participant_table(path)
    for column in ("", "unknown", "score"):
        with pytest.raises(ValueError, match="COVARIATE"):
            tables.project_outcome_vector(table, column)
    for column in ("age", "unknown"):
        with pytest.raises(ValueError, match="COVARIATE"):
            tables.project_dpf_inputs(table, age_column=column)
    for invalid in [np.nan, np.inf, True, None]:
        table.rows[0]["score"] = invalid
        with pytest.raises(ValueError):
            tables.project_outcome_vector(table, "score")
    table.rows[0]["age"] = -1
    with pytest.raises(ValueError):
        tables.project_dpf_inputs(table)
    table.rows[0]["age"] = 18
    for name in ["missing", "age_years", "wave"]:
        with pytest.raises(ValueError):
            tables.project_dpf_inputs(table, wavelength_columns=[name])
    table.rows[0]["include"] = 2
    with pytest.raises(ValueError, match="inclusion"):
        tables.project_dpf_inputs(table)


def test_factor_columns_are_membership_indicators():
    factors = ["site", "cohort", "phase"]
    rows = [dict(zip(factors, case, strict=True)) for case in product("AB", "xyz", "01")]
    names, data = groups._factor_columns(rows, factors)
    np.testing.assert_equal(np.sum(data, axis=1), np.full(12, 3))
    assert names[:2] == ["site[A]", "site[B]"]
    for order, active, count in [(2, 3, 16), (3, 4, 28)]:
        interaction, values = groups._interaction_columns(rows, factors, max_order=order)
        assert len(interaction) == count
        np.testing.assert_equal(np.sum(values, axis=1), np.full(12, active))
        for name, column in zip(interaction, np.array(values).T, strict=True):
            source = np.array(data)[:, [names.index(part) for part in name.split(":")]]
            np.testing.assert_array_equal(column, np.prod(source, axis=1))
    assert groups._interaction_columns(rows, ["phase"]) == ([], [[] for _ in rows])
    with pytest.raises(ValueError, match="two levels"):
        groups._factor_columns(rows[:1], ["phase"])
    assert not groups.validate_site_group_confound([{"site": "S"}])


def test_permutation_experimental_units_and_missing_outcomes():
    rows = [dict(participant_id=str(i), beta=x) for i, x in enumerate([1., 4., "", 7., 3.])]
    design = groups.build_group_design_matrix(rows, design_type="one_sample_t")
    fit = groups.fit_group_glm(design, sensitivity_branches=[{"filter": "invalid"}])
    assert fit.contrasts[0]["n_observations"] == 4
    rows[1]["participant_id"] = "0"
    design = groups.build_group_design_matrix(rows, design_type="one_sample_t")
    with pytest.raises(ValueError, match="one observation"):
        groups.fit_group_glm(design, permutation_count=9)


def test_constant_site_is_not_an_extra_subject_effect():
    rows = [dict(participant_id=str(i), group="A" if i < 2 else "B", site="S", phase=p, beta=i)
            for i in range(4) for p in ("pre", "post")]
    options = dict(design_type="repeated_measures", within_subject_factors=["phase"])
    baseline = groups.build_group_design_matrix(rows, **options, random_effects=["participant_id"])
    augmented = groups.build_group_design_matrix(rows, **options, random_effects=["site", "participant_id"])
    assert augmented.design_matrix == baseline.design_matrix
