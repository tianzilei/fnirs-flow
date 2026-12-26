"""NiMARE offline integration. Small real studysets ship in the pinned optional dependency."""

import json
import shutil
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.operations import OperationContext, create_default_registry
from fnirs_flow.execution.service import ExecutionService
from fnirs_flow.registry.meta_templates import META_OPERATIONS, META_TEMPLATES

EXAMPLE = Path(__file__).resolve().parents[1] / "configs/nimare/roi_decoding.json"
SPHERE = dict(roi_mode="sphere", roi_name="Test", template_id="mni152_2mm", x_mm=-44, y_mm=8, z_mm=34, radius_mm=10)
PARAMS = dict(frequency_threshold=0.001, min_studies=4, inference="neurosynth", prior=0.5, correction="bh")


def test_p0_registry_and_optional_profile():
    from fnirs_flow.registry.dependency_profiles import get_profile_registry

    registry = create_default_registry()
    assert META_OPERATIONS == {"studyset_import", "roi_analysis_selection", "text_term_annotation", "roi_term_decoding"}
    for t in META_TEMPLATES:
        assert registry.get(t.operation).handler_factory_for("core")
        assert not t.capability_manifest.network and not t.capability_manifest.shell
        assert t.dependency_profile_id == "nimare-0.22.1"
        assert t.operation in get_profile_registry().get(t.dependency_profile_id).capabilities
        assert set(t.default_config) == set(t.parameter_specs)


@pytest.fixture(scope="module")
def resources():
    pytest.importorskip("nimare", minversion="0.22.1")
    from nimare.utils import get_resource_path

    return Path(get_resource_path())


@pytest.fixture(scope="module")
def refs(resources):
    from fnirs_flow.analysis.meta_reference import read_studyset

    data, excluded = read_studyset(
        resources / "neurosynth_laird_studyset.json", "laird", feature_group="Neurosynth_TFIDF"
    )
    assert excluded.empty and not data["audit"]["exclusions"]
    return data


def test_compiled_real_studyset_no_optical_input(resources, tmp_path):
    import numpy as np
    from nimare.annotate.text import generate_counts
    from nimare.studyset import Studyset
    from scipy.sparse import load_npz

    src = resources / "neurosynth_laird_studyset.json"
    shutil.copyfile(src, tmp_path / src.name)
    graph = json.loads(EXAMPLE.read_text())
    compile_flow(graph, tmp_path)
    out = tmp_path / "run"
    result = ExecutionService().execute(ExecutionRequest(project_dir=str(tmp_path), outdir=str(out)))
    (run,) = result.run_results
    assert result.successful_runs == 1 and len(run.completed_steps) == 4, run.failed_error
    files = {}
    for atom in run.atom_results:
        assert atom.status == "completed" and atom.provenance["backend_id"] == "core"
        for art in atom.artifacts:
            p = out / art["relative_path"]
            assert sha256(p.read_bytes()).hexdigest() == art["checksum"]
            files[p.name] = p
    selection = json.loads(files["roi_analysis_selection.json"].read_text())["selection"]
    native = Studyset.from_nimads(str(src))
    assert set(selection["selected"]) == set(native.get_analyses_by_coordinate([-44, 8, 34], r=10))
    assert len(selection["selected"]) == 8 and len(selection["background"]) == 9
    matrix = load_npz(files["terms.npz"])
    labels = json.loads(files["axes.json"].read_text())
    expected = generate_counts(native.texts, min_df=3, max_df=0.7)
    np.testing.assert_allclose(matrix.toarray(), expected.loc[labels["ids"], labels["terms"]].values)
    doc = json.loads(files["roi_term_decoding.json"].read_text())
    assert len(doc["results"]) == 62 and doc["audit"]["tested_terms"] == 0
    assert all("pReverse" not in r for r in doc["results"])
    assert "nimare = 0.22.1" in (out / "derivatives/reports/methods.txt").read_text()


def test_real_parquet_checks_original_spaces(resources):
    pytest.importorskip("pyarrow")
    from fnirs_flow.analysis.meta_reference import read_studyset

    path = resources / "nback_vs_flanker_studyset_2026-07"
    data, excluded = read_studyset(path, "fixture")
    audit = data["audit"]
    assert audit["invalid_points"] == 514 and audit["exclusions"]["invalid_coordinates_or_space"] == 58
    assert len(excluded) + len(data["studyset"].analyses) == audit["input_analyses"] == 906
    assert data["studyset"].analyses.study_id.is_unique
    assert set(data["studyset"].points.native_space) == {"TAL", "MNI"}
    other, _ = read_studyset(path, "fixture", study_policy="first_by_id")
    assert other["studyset"].digest != data["studyset"].digest
    assert other["studyset"].analyses.study_id.is_unique
    with pytest.raises(ValueError, match="native space"):
        read_studyset(path, "fixture", space_policy="error")


def test_invalid_reference_and_text_parameters(refs, tmp_path):
    from fnirs_flow.analysis.meta_reference import annotate, read_studyset

    with pytest.raises(ValueError, match="release"):
        read_studyset(tmp_path, " ")
    with pytest.raises(ValueError, match="selection policy"):
        read_studyset(tmp_path, "v1", study_policy="all")
    with pytest.raises(ValueError, match="NIMADS"):
        read_studyset(tmp_path / "data.csv", "v1")
    with pytest.raises(ValueError, match="Missing"):
        read_studyset(tmp_path, "v1")
    texts = refs["texts"]
    field = next(key for key in texts.table if key != "id")
    with pytest.raises(ValueError, match="text field"):
        annotate(texts, "id", "count", 1, 1)
    with pytest.raises(ValueError, match="weighting"):
        annotate(texts, field, "unknown", 1, 1)
    with pytest.raises(ValueError, match="min_df"):
        annotate(texts, field, "tfidf", len(texts.table) + 1, 1)


def test_parquet_joins_reject_misaligned_or_corrupt_data(resources, tmp_path):
    pytest.importorskip("pyarrow")
    import pandas as pd

    from fnirs_flow.analysis.meta_reference import read_studyset

    def save(table, **columns):
        pd.DataFrame(columns).to_parquet(tmp_path / (table + ".parquet"), index=False)

    keys = dict(id=["a", "b"], study_id=["s1", "s2"], contrast_id=["x", "y"])
    coordinates = dict(**keys, space=["MNI", "MNI"], x=[0., 1.], y=[0., 1.], z=[0., 1.])
    save("studies", study_id=["s1", "s2"], name=["A", "B"])
    save("analyses", **keys)
    save("coordinates", **coordinates)
    save("annotations", id=["b", "a"], topic__motor=[2., 1.])
    data, _ = read_studyset(tmp_path, "v1", feature_group="topic")
    assert data["features"].values.toarray().tolist() == [[1.], [2.]]
    save("texts", id=["a", "b"])
    save("annotations", id=["b", "a"], topic__motor=[-1., 1.])
    with pytest.raises(ValueError, match="non-negative"):
        read_studyset(tmp_path, "v1", feature_group="topic")
    save("texts", id=["b", "a"], abstract=["second", "first"])
    data, _ = read_studyset(tmp_path, "v1")
    assert data["texts"].table.abstract.tolist() == ["first", "second"]
    for changes, message in [
        (dict(id=["a", "c"]), "unknown analysis"),
        (dict(study_id=["s2", "s1"]), "disagrees"),
        (dict(space=["invalid", "invalid"]), "No eligible"),
    ]:
        save("coordinates", **{**coordinates, **changes})
        with pytest.raises(ValueError, match=message):
            read_studyset(tmp_path, "v1")
    save("coordinates", **coordinates)
    save("analyses", **{**keys, "study_id": ["s1", "unknown"]})
    with pytest.raises(ValueError, match="Unknown parent"):
        read_studyset(tmp_path, "v1")
    save("analyses", **{**keys, "contrast_id": ["x", ""]})
    with pytest.raises(ValueError, match="study/analysis key"):
        read_studyset(tmp_path, "v1")


def test_nimads_without_optional_titles(resources, monkeypatch):
    from types import SimpleNamespace

    import pandas as pd
    from nimare.studyset import Studyset

    from fnirs_flow.analysis.meta_reference import _nimads

    keys = pd.DataFrame(dict(id=["a"], study_id=["s"], contrast_id=["c"]))
    source = SimpleNamespace(metadata=keys, texts=pd.DataFrame(), coordinates=keys.copy())
    monkeypatch.setattr(Studyset, "from_nimads", lambda path, target: source)
    analyses, _, annotations = _nimads("reference.json", "")
    assert analyses.equals(keys) and annotations is None


def test_native_features_and_row_permutations(refs):
    from fnirs_flow.analysis.meta_roi import decode, select

    ref = refs["studyset"]
    f = refs["features"]
    selected = select(ref, SPHERE)
    a = decode(ref, selected, f, PARAMS)
    assert a["audit"]["tested_terms"] == 0 and len(a["results"]) > 0
    reordered = replace(f, ids=f.ids[::-1], values=f.values[::-1])
    assert a["results"] == decode(ref, selected, reordered, PARAMS)["results"]
    with pytest.raises(ValueError, match="mismatch"):
        decode(ref, selected, replace(f, digest="different"), PARAMS)
    with pytest.raises(ValueError, match="partition"):
        decode(ref, {**selected, "selected": selected["background"]}, f, PARAMS)
    with pytest.raises(ValueError, match="min_studies"):
        decode(ref, selected, f, {**PARAMS, "min_studies": 1000})


def test_channel_roi_strict_mapping(refs):
    from fnirs_flow.acquisition.spatial import register_mni
    from fnirs_flow.analysis.meta_roi import select

    ref = refs["studyset"]
    reg = register_mni(
        [{"channel_id": 7, "cortex_mni_mm": [-44, 8, 34]}], input_stage="mni_cortex", template_id="mni152_2mm"
    )
    params = dict(
        roi_mode="channel", channel_id=7, roi_name="Independent channel", template_id="mni152_2mm", radius_mm=10
    )
    assert select(ref, params, reg)["selected"] == select(ref, SPHERE)["selected"]
    for bad in (
        {"stage": "mni_head"},
        {"unit": "m"},
        {"template_id": "unknown"},
        {"channels": []},
        {"channels": reg["channels"] * 2},
    ):
        with pytest.raises(ValueError):
            select(ref, params, {**reg, **bad})
    for bad in (
        {"radius_mm": 0},
        {"x_mm": float("nan")},
        {"radius_mm": 1e4},
        {"x_mm": 1e4},
        {"template_id": "unknown"},
    ):
        with pytest.raises(ValueError):
            select(ref, {**SPHERE, **bad})
    with pytest.raises(ValueError, match="Ambiguous"):
        select(ref, SPHERE, reg)


def test_binary_mask_world_affine(refs, tmp_path):
    import nibabel as nib
    import numpy as np

    from fnirs_flow.analysis.meta_roi import select

    ref = refs["studyset"]
    first = ref.points.iloc[0]
    grid = np.eye(4)
    # The central voxel maps to the first world peak after rotation, scaling and translation.
    grid[:3, :3] = [[0, -2, 0], [1, 0, 0], [0, 0, 3]]
    grid[:3, 3] = first[["x", "y", "z"]].to_numpy(float) - [-2, 1, 3]
    data = np.zeros((3, 3, 3), dtype=np.uint8)
    path = tmp_path / "roi.nii.gz"
    p = dict(roi_mode="mask", roi_name="Test", template_id="mni152_2mm")
    for value in [0, 2, 1]:
        data[1, 1, 1] = value
        img = nib.Nifti1Image(data, grid)
        img.header.set_xyzt_units("mm")
        nib.save(img, path)
        if value != 1:
            with pytest.raises(ValueError, match="binary"):
                select(ref, p, mask=path)
        else:
            result = select(ref, p, mask=path)
            assert first.id in result["selected"]
            assert result["roi"]["mask_sha256"] == sha256(path.read_bytes()).hexdigest()


def test_standalone_title_csv_and_project_boundary(resources, tmp_path):
    from fnirs_flow.execution.meta_handlers import text_term_annotation

    file = tmp_path / "texts.csv"
    file.write_text("source_id,title\na,motor motor\nb,memory\nc,\n")
    p = dict(_base_dir=tmp_path, text_path=file.name, text_column="title", weighting="count", min_df=1, max_df=1)
    f = text_term_annotation(OperationContext(None, None, p))["features"]
    assert f.ids == ["a", "b"] and f.audit["missing_text"] == ["c"]
    assert f.values[0, f.terms.index("motor")] == 2
    with pytest.raises(ValueError, match="inside the project"):
        text_term_annotation(OperationContext(None, None, {**p, "text_path": str(EXAMPLE)}))
    file.write_text("source_id,title\na,test\na,again\n")
    with pytest.raises(ValueError, match="unique"):
        text_term_annotation(OperationContext(None, None, p))


def test_independent_reverse_test_and_sparse_terms(resources, monkeypatch):
    import numpy as np
    import pandas as pd
    from scipy.sparse import csr_matrix
    from scipy.stats import chi2_contingency
    from statsmodels.stats.multitest import multipletests

    from fnirs_flow.analysis.meta_reference import Features, StudysetRef
    from fnirs_flow.analysis.meta_roi import decode

    ids = [str(i) for i in range(120)]
    keys = pd.DataFrame(dict(id=ids, study_id=ids))
    ref = StudysetRef("test", keys, keys)
    groups = dict(reference_sha256="test", roi={}, selected=ids[:60], background=ids[60:])
    weights = np.zeros((120, 4))
    weights[:25, 0] = weights[60:70, 0] = 1
    weights[:10, 1] = weights[60:80, 1] = 1
    weights[:5, 2] = 1
    weights[:, 3] = 1
    f = Features("test", ids, ["motor", "attention", "rare", "constant"], csr_matrix(weights), {"weighting": "count"})
    doc = decode(ref, groups, f, PARAMS)
    rows = {r["term"]: r for r in doc["results"]}
    p = [chi2_contingency([[u, 60 - u], [v, 60 - v]], correction=False)[1] for u, v in ((25, 10), (10, 20))]
    np.testing.assert_allclose([rows[t]["pReverse"] for t in f.terms[:2]], multipletests(p, method="fdr_bh")[1])
    assert rows["rare"]["pReverse"] is None and rows["constant"]["pReverse"] is None
    assert doc["audit"]["tested_terms"] == 2 and rows["motor"]["zReverse"] > 0
    for bad in ({"prior": 1}, {"correction": ""}, {"frequency_threshold": 0}, {"min_studies": 1.5}):
        with pytest.raises(ValueError):
            decode(ref, groups, f, {**PARAMS, **bad})
    # The constant column keeps all studies informative, leaving one testable term.
    single = replace(f, terms=["motor", "constant"], values=f.values[:, [0, 3]])
    result = decode(ref, groups, single, PARAMS)
    assert "forward_test_suppressed" in result["audit"]
    assert "pForward" not in result["results"][0]
    assert "pReverse" in result["results"][0]
    with pytest.raises(ValueError, match="Term matrix"):
        decode(ref, groups, replace(f, ids=ids[:-1]), PARAMS)
    with pytest.raises(ValueError, match="Unknown inference"):
        decode(ref, groups, f, {**PARAMS, "inference": "unknown"})
    with pytest.raises(ValueError, match="Both groups"):
        decode(ref, groups, replace(f, ids=ids[:60], values=f.values[:60]), PARAMS)
    with monkeypatch.context() as patch:
        patch.setattr("fnirs_flow.analysis.meta_roi.MAX_INFERENCE_CELLS", 239)
        with pytest.raises(ValueError, match="matrix exceeds"):
            decode(ref, groups, f, PARAMS)

    def invalid_statistics(*args, features, **kwargs):
        return pd.DataFrame({"pReverse": np.nan}, index=features)

    monkeypatch.setattr("nimare.decode.discrete.neurosynth_decode", invalid_statistics)
    with pytest.raises(ValueError, match="Nonfinite NiMARE"):
        decode(ref, groups, f, PARAMS)


def test_invalid_roi_grids_and_outside_coordinates(refs, tmp_path):
    import nibabel as nib
    import numpy as np

    from fnirs_flow.analysis.meta_roi import _mask_hits, select

    ref = refs["studyset"]
    path = tmp_path / "mask.nii"
    params = dict(roi_mode="mask", roi_name="Test", template_id="mni152_2mm")
    with pytest.raises(ValueError, match="Specify the ROI"):
        select(ref, {**SPHERE, "roi_name": " "})
    with pytest.raises(ValueError, match="Radius"):
        select(ref, {**params, "radius_mm": 1}, mask=path)
    with pytest.raises(ValueError, match="NIfTI"):
        select(ref, params, mask=path.with_suffix(".txt"))
    data = np.ones((2, 2, 2), dtype=np.uint8)
    img = nib.Nifti1Image(data, np.eye(4))
    nib.save(img, path)
    with pytest.raises(ValueError, match="3-D mm"):
        select(ref, params, mask=path)
    img.header.set_xyzt_units("mm")
    img.set_sform(None, code=0)
    nib.save(img, path)
    with pytest.raises(ValueError, match="explicit affine"):
        select(ref, params, mask=path)
    img.set_sform(np.diag([0., 1., 1., 1.]), code=2)
    nib.save(img, path)
    with pytest.raises(ValueError, match="Singular"):
        select(ref, params, mask=path)
    img.set_sform(np.eye(4), code=2)
    nib.save(img, path)
    hits, info = _mask_hits(path, np.array([[1., 1., 1.], [1e25, 0., 0.]]))
    assert hits.tolist() == [True, False] and info["outside_grid"] == 1
