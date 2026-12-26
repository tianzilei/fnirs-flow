import json

import numpy as np
import pytest

from fnirs_flow.execution import meta_handlers as meta
from fnirs_flow.execution import project_inputs as planner
from fnirs_flow.execution import scientific_inputs as sci
from fnirs_flow.execution.operation_contracts import OperationContext


def node(name, **options):
    return dict(atom_id=name, operation=name, parameters=options)


def test_project_sources_and_reference_files(tmp_path):
    ref = tmp_path / "ref"
    ref.mkdir()

    def study(value):
        return planner.project_run(
            dict(atoms=[node("studyset_import", studyset_path=str(value), release="r", feature_group="words")]),
            tmp_path,
        )

    with pytest.raises(ValueError, match="inside"):
        study(tmp_path.parent)
    for name in ("studies", "analyses", "coordinates", "annotations"):
        with pytest.raises(ValueError, match=name):
            study("ref")
        (ref / (name + ".parquet")).touch()
    assert study("ref") == "reference"
    for value in ["", "bad.csv"]:
        (tmp_path / "bad.csv").touch()
        with pytest.raises(ValueError, match="array_file|npy"):
            planner.array_reference(tmp_path, dict(array_file=value, sha256="a" * 64))
    text = dict(atoms=[node("text_term_annotation", text_path="text.csv", min_df=1, max_df=1.0)])
    with pytest.raises(ValueError, match="text_path"):
        planner.project_run(text, tmp_path)
    (tmp_path / "text.csv").touch()
    assert planner.project_run(text, tmp_path) == "reference"


def test_registration_requires_geometry_and_reference(tmp_path):
    selection = node("roi_analysis_selection", roi_name="region", template_id="mni152_2mm", channel_id=1, radius_mm=4.0)
    reg = node("nirs_spm_spatial_registration")
    dag = dict(
        atoms=[reg, selection],
        edges=[dict(target=selection["atom_id"], target_handle=port) for port in ("registration", "studyset")],
    )
    assert planner.standalone_kind(dag) is None
    (tmp_path / "coords").touch()
    reg["parameters"]["geometry_path"] = "coords"
    with pytest.raises(ValueError, match="reference_dir"):
        planner.project_run(dag, tmp_path)
    reg["parameters"]["reference_dir"] = "."
    assert planner.project_run(dag, tmp_path) == "reference"


def test_scientific_inputs_preserve_channels_and_named_columns(tmp_path):
    matrix = [[0.0, 2.0], [2.0, 0.0]]
    table = sci._read_table([dict(a=0, b=2), dict(a=2, b=0)])
    np.testing.assert_array_equal(
        sci._array(table), sci._array(dict(node_names=["a", "b"], connectivity_matrix=matrix))
    )
    with pytest.raises(ValueError, match="named"):
        sci._read_table([[1.0, 2.0]])
    p = tmp_path / "measurements.csv"
    p.write_text("subject,condition,y\n01,a,3\n1,b,2\n")
    assert sci._read_table(p)["subject"].tolist() == ["01", "1"]
    p.write_text("subject,y,y\nx,1,2\n")
    with pytest.raises(ValueError, match="duplicate"):
        sci._read_table(p)


def test_mne_replacement_returns_an_independent_signal():
    from tests.test_mne_channel_alignment import raw

    source = raw()
    data = source.get_data()
    result = sci._replace_raw(source, -data)
    np.testing.assert_array_equal(result.get_data(), -data)
    np.testing.assert_array_equal(source.get_data(), data)
    with pytest.raises(ValueError, match="identity"):
        sci._replace_raw(source, data[1:])


def context(root, **kw):
    return OperationContext(None, None, {"_base_dir": root, **kw})


def test_meta_input_guards(tmp_path):
    pytest.importorskip("pandas")
    with pytest.raises(ValueError, match="Set studyset_path"):
        meta.studyset_import(context(tmp_path))
    with pytest.raises(ValueError, match="Required input"):
        meta.roi_analysis_selection(context(tmp_path))
    (tmp_path / "text.txt").touch()
    for change in [{}, dict(text_path="text.txt"), dict(text_path="a.csv", _inputs={"texts": 1})]:
        with pytest.raises(ValueError, match="either|CSV|texts"):
            meta.text_term_annotation(context(tmp_path, **change))


def test_real_local_nimare_tables(tmp_path):
    pytest.importorskip("nimare", minversion="0.22.1")
    import shutil
    from pathlib import Path

    from nimare.utils import get_resource_path
    from scipy.sparse import load_npz

    from tests.test_meta_decoding import PARAMS, SPHERE

    study = "neurosynth_laird_studyset.json"
    shutil.copyfile(Path(get_resource_path()) / study, tmp_path / study)
    out = tmp_path / "results"
    ref = meta.studyset_import(
        context(tmp_path, studyset_path=study, release="laird", feature_group="Neurosynth_TFIDF", _outdir=out)
    )
    features = ref["features"]
    assert json.loads((out / "axes.json").read_text())["ids"] == features.ids
    assert (load_npz(out / "terms.npz") != features.values).nnz == 0
    roi = meta.roi_analysis_selection(context(tmp_path, _outdir=out, _inputs=ref, **SPHERE))
    selected = roi["selection"]["selected"]
    assert len((out / "roi_hit_studies.tsv").read_text().splitlines()) == 1 + len(selected)
    decoded = meta.roi_term_decoding(context(tmp_path, _outdir=out, _inputs={**ref, **roi}, **PARAMS))
    assert decoded["audit"]["tested_terms"] == 0 and decoded["warnings"]
    counts = (features.values >= PARAMS["frequency_threshold"]).sum(axis=0)
    retained = np.count_nonzero(np.asarray(counts) >= PARAMS["min_studies"])
    assert len((out / "roi_terms.tsv").read_text().splitlines()) == retained + 1
    f = tmp_path / "docs.tsv"
    f.write_text("source_id\tabstract\n01\tmusic emotion\n02\tfear emotion\n")
    data = meta.text_term_annotation(context(tmp_path, text_path=f.name, min_df=1, max_df=1.0, weighting="count"))
    assert data["features"].ids == ["01", "02"]


def test_empty_scientific_table(tmp_path):
    file = tmp_path / "data.csv"
    file.touch()
    with pytest.raises(ValueError, match="delimiter"):
        sci._read_table(file)


def test_in_memory_reference_needs_no_artifact_directory(tmp_path):
    pytest.importorskip("nimare", minversion="0.22.1")
    import shutil
    from pathlib import Path

    from nimare.utils import get_resource_path

    from tests.test_meta_decoding import SPHERE

    file = "neurosynth_laird_studyset.json"
    shutil.copyfile(Path(get_resource_path()) / file, tmp_path / file)
    dataset = meta.studyset_import(context(tmp_path, studyset_path=file, release="laird"))
    assert "features" not in dataset
    selection = meta.roi_analysis_selection(context(tmp_path, _inputs=dataset, **SPHERE))
    assert set(selection["selection"]["selected"]) <= set(dataset["studyset"].analyses.id)
    f = tmp_path / "texts.csv"
    f.write_text("id,abstract\n01,language emotion\n02,music emotion\n")
    texts = meta.text_term_annotation(context(tmp_path, text_path=f.name, min_df=1, max_df=1.0))
    assert texts["features"].ids == ["01", "02"]
    assert set(tmp_path.iterdir()) == {tmp_path / file, f}


def test_descriptive_nonconstant_terms_need_no_sparse_warning(tmp_path):
    import pandas as pd
    from scipy.sparse import csr_matrix

    from fnirs_flow.analysis.meta_reference import Features, StudysetRef

    ids = list(map(str, range(120)))
    keys = pd.DataFrame(dict(id=ids, study_id=ids))
    ref = StudysetRef("release", keys, keys)
    selection = dict(reference_sha256="release", roi={}, selected=ids[:60], background=ids[60:])
    weights = np.zeros((120, 2))
    weights[::2, 0] = 1
    weights[1::2, 1] = 1
    features = Features("release", ids, ["music", "motor"], csr_matrix(weights), {"weighting": "count"})
    result = meta.roi_term_decoding(
        context(
            tmp_path,
            _inputs=dict(studyset=ref, selection=selection, features=features),
            frequency_threshold=0.5,
            min_studies=2,
        )
    )
    assert not result.get("warnings")
    assert all(r["selected_fraction"] == 0.5 for r in result["results"])
