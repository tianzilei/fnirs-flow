# Literature-based functional decoding of a cortical ROI

This workflow compares the frequency of terms in reference studies that report a peak in an ROI with their frequency in the remaining eligible studies. A result describes the reference literature. It cannot identify a participant's mental state, establish activation in a recording or validate the choice of an ROI selected from the same data.

## Run the small offline example

Install the `nimare` optional extra in a separate environment. It pins [NiMARE 0.22.1](https://github.com/neurostuff/NiMARE/releases/tag/0.22.1), including full study and analysis keys, and requires Nilearn 0.12 or 0.13. The four operations run in the main Python process. They never fetch a database. The [example Flow](../../configs/nimare/roi_decoding.json) uses a small NIMADS studyset bundled with NiMARE. Its settings illustrate the interface.

```sh
python -m pip install -e '.[nimare]'
python - <<'PY'
import json
import shutil
from pathlib import Path
from tempfile import mkdtemp

from nimare.utils import get_resource_path
from fnirs_flow.compiler.compiler import compile_flow
from fnirs_flow.execution.models import ExecutionRequest
from fnirs_flow.execution.service import ExecutionService

project = Path(mkdtemp(prefix="fnirs-roi-"))
name = "neurosynth_laird_studyset.json"
shutil.copyfile(Path(get_resource_path()) / name, project / name)
flow = json.loads(Path("configs/nimare/roi_decoding.json").read_text())
compile_flow(flow, project)
result = ExecutionService().execute(ExecutionRequest(project_dir=str(project)))
assert result.successful_runs == 1, result.run_results
print(next(project.rglob("roi_terms.tsv")))
PY
```

The example selects 8 of 17 analyses by a 10 mm sphere around (−44, 8, 34) mm. It reports 62 terms descriptively. It needs neither an optical recording nor a data manifest. With an existing manifest, the regular run selection rules apply. For a shared, fixed reference analysis, use a dedicated project to avoid repeating it for each participant.

## Run in a WebUI project

Use a dedicated project for a fixed ROI. Put the studyset and any text, mask or geometry files under the project's output root alongside `compiled/`. Set project-relative paths in the Flow. Use a distinct directory such as `inputs/neurostore` for the source release. Keep it outside the generated `derivatives/` and `attempts/` trees. The same paths resolve during validation of local inputs, dry-run and execution. Missing files prevent launch. After a successful run, inspect the saved attempt and its export package.

A channel query can include `nirs_spm_spatial_registration` in `nfri_without_mri` mode with a measured `geometry_path` and a local `reference_dir`. With all inputs configured this graph runs once without a recording manifest. The selected channel must exist in the registered probe. Recording filters apply only to recording-based runs.

## Connect the ports

Search for `nimare` in the Atom library. Each template ID is `atom_` followed by the operation. Use one reference release for all three decoder inputs. The graph carries typed values in memory. Generated JSON and TSV files are audit records.

| Source and port | Destination and port | Purpose |
| --- | --- | --- |
| `studyset_import.texts` | `text_term_annotation.texts` | Text keyed by full analysis ID |
| `studyset_import.studyset` | `roi_analysis_selection.studyset` and `roi_term_decoding.studyset` | Identical eligible analyses and MNI points |
| `nirs_spm_spatial_registration.registration` | `roi_analysis_selection.registration` | Required in channel mode only |
| `roi_analysis_selection.selection` | `roi_term_decoding.selection` | Disjoint hit and background sets |
| `text_term_annotation.features` or `studyset_import.features` | `roi_term_decoding.features` | Choose one matrix for the same studyset |

### Reference and annotation

Set `studyset_path` to a local NIMADS JSON file or extracted [NeuroStore release](https://nimare.readthedocs.io/en/stable/generated/nimare.extract.fetch_neurostore.html) directory inside the project. Set `release` to its version. Files used by the importer are hashed. Parquet imports select the needed columns from studies, analyses, coordinates and optional text and annotation tables. Existing numeric native features require an explicit prefix such as `Neurosynth_TFIDF`. Check the meaning of that feature group before interpreting results.

The importer checks original spaces before transforming Talairach coordinates with NiMARE's `tal2mni`. It accepts MNI, mni152_2mm, TAL and Talairach. `space_policy=exclude` removes an entire analysis if any point is nonfinite or uses an unsupported space. Choose `error` to stop instead. Analyses without points are excluded. `study_policy=unique_only` retains studies with exactly one eligible analysis. `first_by_id` takes the lexicographically first eligible full ID per study, independent of ROI hits. Review this choice for selection bias. Different study IDs may still share participants.

Choose an available text field explicitly. A study description may differ from its abstract. Text weights use English unigrams and bigrams, NiMARE's stop list and the same vectorizers as [generate_counts](https://github.com/neurostuff/NiMARE/blob/0.22.1/nimare/annotate/text.py). We keep the sparse matrix. Set `min_df` as a positive integer document count and `max_df` as a fraction in (0, 1]. The standalone `text_path` alternative accepts CSV or TSV with a unique `id` or `source_id` and the selected text column. Such a matrix is bound to that file and cannot be silently substituted for a studyset's annotations.

### Spatial selection

Record the origin and rationale in `roi_name`. Use one mode.

- **channel** requires a matching `template_id`, original `channel_id`, positive `radius_mm` and a `SpatialRegistrationResult` with `stage=mni_cortex`, `unit=mm` and `cortex_mni_mm`. The input must declare `mni152_2mm` or the explicit `NIRS-SPM_v4_r1_NFRI_17` approximation. NFRI carries the available across-reference dispersion into the report. Check registration error and optical coverage independently. The radius defines a literature search neighborhood.
- **sphere** uses `x_mm`, `y_mm`, `z_mm` and `radius_mm` in `mni152_2mm`. A peak exactly on the boundary counts.
- **mask** uses `mask_path` to a nonempty binary 3-D NIfTI with an explicit mm affine. Declare `mni152_2mm` only after checking alignment. World points are mapped to the nearest voxel center. Points outside the grid cannot hit. The workflow does not estimate a spatial transform.

One or more hits select an analysis once. Empty hit or background groups stop execution. The ROI need not be inferred from the measured signal. Raw optodes, scalp midpoints and channel numbers alone do not define cortical locations.

### Term table and inference

Set a positive inclusive `frequency_threshold` in the chosen weighting and an integer `min_studies` across both groups. Missing texts and zero vectors are excluded before computing denominators. Scores are sorted by the signed difference in prevalence. Descriptive mode is the initial setting. The `neurosynth` option requires an explicit `prior` between 0 and 1 and a correction of `bh`, `by` or `bonferroni`.

For each retained term, the smallest expected cell in the 2×2 table must reach five for testing. Other rows keep descriptive frequencies. The eligible binary matrix is capped at 64 million cells for the dense NiMARE step. Forward uniformity tests also require multiple terms and adequate mean expected counts. The [NiMARE discrete decoder](https://nimare.readthedocs.io/en/stable/generated/nimare.decode.discrete.NeurosynthDecoder.html) returns adjusted p-values separately for forward and reverse tests within this ROI. Interpret reverse probabilities conditional on the configured prior. Multiple ROIs, radii, corpora or selection rules require a separate analysis plan and correction across the larger family.

## Audit files and tests

Under `derivatives/scientific/<run_id>/atoms/`, inspect `eligible.tsv`, `excluded.tsv`, `axes.json`, `roi_hit_studies.tsv` and `roi_terms.tsv`. Standalone runs use `reference` as the run ID. The portable ZIP includes these tables and JSON reports. The sparse working matrix `<run_id>/atoms/<atom_folder>/terms.npz` stays local. Match its atom folder to `axes.json`. For an exclusion table over 1 MiB, the local database atom folder contains `excluded.tsv.gz`. The portable `studyset_import.json` records reason counts, the row count and the SHA-256 of the uncompressed TSV. Preserve the local files separately for long-term storage. Keep the original reference release to reproduce the matrix. The four operation JSON files include source hashes, missing rows, matched peak evidence, group counts or test settings. The hit table precedes removal of uninformative texts. Use `excluded_uninformative` in the decoder audit to reconcile group sizes. No source abstracts are written to these output files.

Run `python -m pytest -q tests/test_meta_decoding.py` after installing pytest. The tests use the small studysets installed with the optional NiMARE dependency. They check coordinate spaces, channel mapping, exclusions and an independent calculation of the corrected association tests.
