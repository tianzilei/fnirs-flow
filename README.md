# <img src="fnirs_flow/resources/webui/dist/fnirs-flow.svg" width="36" height="36" align="center" alt=""> fnirs-flow

GUI-enabled fNIRS analysis toolbox and reproducibility framework. fnirs-flow
uses Flow graphs to orchestrate preprocessing, validation, execution, and
reproducibility workflows with an MNE-NIRS execution backend.

**v1.3.4** · [Reissued 26 December 2026](https://github.com/tianzilei/fnirs-flow/releases/tag/v1.3.4) · Python 3.10+

This build replaces the [original v1.3.4](https://github.com/tianzilei/fnirs-flow/commit/3b05e0951a37f4591d4a792ed967a9f91a4a5424)
under the same version number. It preserves event timing and contrast weights,
corrects participant summaries for repeated runs, and detects conflicting
imports. The bundled WebUI now uses Axios 1.23.0.
If you analyzed data with the earlier build, see
[which results to rerun](CHANGELOG.md#upgrading-from-the-original-build).

## Quick Start

### Install the reissued wheel

Download the wheel, source distribution and `SHA256SUMS` from the
[release page](https://github.com/tianzilei/fnirs-flow/releases/tag/v1.3.4)
into a fresh directory. From that directory, verify both files and install
the WebUI and MNE backend in a clean Python environment.

```bash
shasum -a 256 -c SHA256SUMS
python -m pip install "fnirs_flow-1.3.4-py3-none-any.whl[api,mne]"
fnirs-flow webui
```

**Already using 1.3.4?** Pip can keep the earlier installation because the
version is unchanged. In an existing environment, remove the old package
with `python -m pip uninstall fnirs-flow` before installing the verified wheel.
Record the new wheel's SHA-256 or the full Git commit alongside your analysis.

### Installation

For an editable installation, use the repository root of a fresh checkout
of the reissued `v1.3.4` tag. Choose the profile that matches your workflow.

```bash
# Basic installation for core models and validation
pip install -e .

# Local WebUI and MNE-NIRS execution
pip install -e ".[api,mne]"

# Core and optional scientific, acquisition, and ML operations
pip install -e ".[full]"

# Cedalion 26.5.1, in a separate Python 3.11/3.12 environment; requires Git
pip install -e ".[api,cedalion]"

# Or use conda
conda env create -f environment.yml
```

### Backend Lazy Loading

The MNE backend requires MNE >=1.12.1,<1.13. Python 3.10 uses NumPy <2;
Python 3.11+ uses NumPy ≥2.1. The default Conda environment uses
Python 3.11+ and NumPy 2. Cedalion 26.5.1 requires a separate environment
because its MNE 1.9.x requirement conflicts with the current MNE-NIRS profile.
MNE 1.13.2 failed the millimetre SNIRF landmark roundtrip check; the public
profile remains on the validated 1.12 series.

Flow saves use optimistic concurrency: read the Flow's `ETag`, then send it
in `If-Match` when calling `PUT /api/projects/{id}/flow`. Missing conditions
return 428 and stale versions return 409. The WebUI supplies these headers
and preserves conflicting drafts for download or explicit reload. API clients
must read the saved Flow before their first update. See the
[HTTP Flow save contract](docs/specs/fnirs_flow_public_api.md#11-http-flow-saves).

fnirs-flow uses a lazy-loading architecture. Backends load only when needed:

| Scenario | Behavior |
|---|---|
| Import library or browse MethodAtoms | Does not load any backend (MNE/Cedalion) |
| Compile a Flow | Does not load backends; reads metadata only |
| Execute an MNE MethodAtom | Loads MNE-NIRS on demand |
| Execute a Cedalion MethodAtom | Loads Cedalion on demand |
| Cedalion is not installed | Returns a structured error; does not fall back to MNE and does not auto-install |

Check the backend availability and dependency profile in the active
environment with `backends`.

```bash
python cli.py backends
```

### Four-Step Workflow

```bash
# 1. Validate a flow configuration
python cli.py validate configs/demo_task_glm_real.json

# 2. Compile it into an executable plan
python cli.py compile configs/demo_task_glm_real.json --outdir outputs/demo

# 3. Discover a local BIDS-NIRS dataset
python cli.py discover bids-nirs-tapping --outdir outputs/demo \
  --data-root /path/to/bids-nirs-dataset

# 4. Run the analysis; requires MNE-NIRS
python cli.py run outputs/demo --outdir outputs/demo \
  --data-root /path/to/bids-nirs-dataset
```

For an expert task Flow, select `ar1` in the First-level GLM atom's noise
model parameter or set `config.noise_model` to `ar1` on that atom in a
current-schema Flow. The default is OLS. AR(1) uses Prais–Winsten fitting and
exports channel contrast standard errors, t statistics, p values, and residual
degrees of freedom. See the [MNE noise model contract](docs/specs/fnirs_flow_public_api.md#mne-task-glm-noise-model).

### Analysis methods and references

Each run writes a UTF-8 plain-text report to `derivatives/reports/methods.txt`.
The vendor-processed Hb workflow writes `derivatives/processed_hb_first_level/methods.txt`.
The report describes the procedures, records parameter values and lists references
for the methods used. Check execution notes for skipped steps and partial runs.

On the WebUI export page, select a run and open **Methods and references** to
read the report, copy the text or download the TXT file. The ZIP includes the
same report. Partial runs with saved results offer the TXT separately. Selecting
the current compiled plan gives a prospective description in `methods.txt`.
Historical runs without a saved report have no run-specific preview.

Execution summaries record the publication status, the report checksum and a
digest of the compiled inputs. If the plan changes, run it again before exporting
the new results. A failed report write leaves the analysis tables available and
records the failure in the execution summary or the processed Hb analysis manifest.

### Start the WebUI

Source development requires Node.js 22.12 or later. Install the locked
dependencies with `npm --prefix webui ci` before starting a development server.

```bash
# Option 1: production mode (recommended)
python cli.py webui
# Production mode serves the prebuilt WebUI bundled in the wheel
# Visit http://127.0.0.1:8000

# Option 2: development mode with frontend hot reload
python cli.py webui --dev
# Starts both the Vite dev server and backend
# Frontend: http://localhost:3000
# Backend: http://127.0.0.1:8000

# Option 3: start frontend and backend separately
python -m uvicorn fnirs_flow.api.app:app --reload   # Backend :8000
npm --prefix webui run dev                          # Frontend :3000
```

**CLI parameters**:

- `--port PORT` sets the port. The default is 8000.
- `--host HOST` sets the bind address. The default is 127.0.0.1.
- `--dev` enables frontend hot reload.

---

## Guided task analysis

Use **Analyze my data** in the local WebUI for a standard BIDS-NIRS task
dataset with SNIRF recordings and matching `events.tsv` files. **Set up the
example** uses the [public finger-tapping dataset](https://doi.org/10.5281/zenodo.5529797).
Download and extract the dataset, then select its root as the project data
folder. The guided path uses the MNE-NIRS environment.

Before launching the WebUI, include the dataset root or its parent in
`FNIRS_ALLOWED_PATH_ROOTS`. **Operator Signature** records a typed name and
the server time. Anyone with access to these actions, including a script or
AI tool, can supply a name. The server does not verify the signer's identity.

AI may sign and carry out the analysis on your behalf. At export, review the
selected run and its contents yourself and confirm the export. Whoever
publishes or uploads the material remains responsible for its contents,
even if AI signed. See [final export review](docs/specs/fnirs_flow_harness.md#ai-operation-and-final-review).

Find recordings, choose the contrast and short-channel regression, then
select **Save and check task**. Review the effective model and recording scope,
type your name in **Operator Signature**, and select **Sign & Confirm**.
**Run recording preview** produces first-level results for one recording.
After reviewing it, select **Run full analysis** to run the approved
batch. **Export full analysis package** opens the same final review as
**Create ZIP** for that run. **Open expert Flow** shows the saved
configuration and its MethodAtoms.

With the local WebUI server running, `python cli.py task actions` lists the
model actions, including plan confirmation and archiving. The additional
`create_project` action in `task actions --audience host` still requires the
configured operator credential. Run an action with its JSON arguments
from a file or standard input. For a project started in WebUI, use its project
ID and the formal run's ID to export the same verified package.

```bash
printf '%s\n' '{"run_id":"RUN_ID"}' | python cli.py task export_formal --project-id PROJECT_ID --input -
```

In **Export Package**, select a completed run and inspect **Files to export**.
**Create ZIP** opens **Review ZIP contents**. Check the run ID and file list.
For a new local archive, enter a name in **Operator Signature**. Select
**Confirm & Create ZIP** to create and verify the download, then automatically
archive that run locally. Cancel to leave the run and any previous ZIP unchanged.
If local archiving fails, download the verified ZIP and retry from **Create ZIP**.

Execution History keeps the run available and shows the plan and archive
signatures separately. Exporting an archived run again preserves its original
archive and signature. Exporting only the current plan leaves all runs in place.

For automation, the direct `export_formal` and `archive_formal` commands
remain separate. To archive a run explicitly after a direct export, use

```bash
printf '%s\n' '{"attempt_id":"RUN_ID","archived_by":"Researcher"}' | python cli.py task archive_formal --project-id PROJECT_ID --input -
```

Keep the returned archive file with the project when moving it to another
installation. Put it in that installation's `.run_archives` directory under
the project store. The original run ID still selects the same evidence.

Use `--api-url` when the local server uses a port other than 8000. The CLI
uses `FNIRS_API_KEY` when the server requires an API key. Action results are
JSON. Keep an idempotency key when submitting a preview or formal run so
`recover_submission` can look up the same attempt after a lost response.

Set `FNIRS_GUIDED_TASK=0` when launching the server to disable the guided
entry points. Existing run evidence remains available for viewing and export.

---

## CLI Reference

| Command | Purpose | Example |
|---|---|---|
| `validate` | Validate a flow JSON file | `python cli.py validate configs/demo_task_glm_real.json` |
| `compile` | Compile a flow into plan, DAG, and manifests | `python cli.py compile configs/demo_task_glm_real.json --outdir outputs/demo` |
| `discover` | Discover and register public datasets | `python cli.py discover bids-nirs-tapping --outdir outputs/demo --data-root /path/to/bids-nirs-dataset` |
| `prepare-nirs` | Stage MATLAB recordings and event tables | `python cli.py prepare-nirs /path/to/recordings --outdir outputs/staged` |
| `infer-stimuli` | Estimate exploratory Hb response times | `python cli.py infer-stimuli /path/to/recordings --outdir outputs/review --durations 0 8` |
| `fit-mixed` | Fit a random-intercept model | `python cli.py fit-mixed data.tsv --outcome estimate --group participant --factor condition --output model.json` |
| `dry-run` | Enumerate all subject/session/run combinations without execution | `python cli.py dry-run outputs/demo --outdir outputs/demo` |
| `run` | Execute analysis with MNE-NIRS | `python cli.py run outputs/demo --outdir outputs/demo --data-root /path/to/bids-nirs-dataset` |
| `export` | Export a reproducibility package | `python cli.py export outputs/demo --outdir outputs/demo` |
| `rerun` | Rerun an imported package | `python cli.py rerun outputs/imported_package` |
| `import-homer3` | Import Homer3 configuration into fnirs-flow atoms | `python cli.py import-homer3 pipeline.cfg --outdir outputs/imported` |
| `import-analyzir` | Import an AnalyzIR R script into fnirs-flow atoms | `python cli.py import-analyzir pipeline.R --outdir outputs/imported` |
| `export-homer3` | Export atoms to Homer3 configuration | `python cli.py export-homer3 atoms.json --outdir outputs/homer3` |
| `export-analyzir` | Export atoms to an AnalyzIR R script | `python cli.py export-analyzir atoms.json --outdir outputs/analyzir` |
| `webui` | Start the WebUI server | `python cli.py webui` or `python cli.py webui --dev` |
| `backends` | Show backend status and capabilities | `python cli.py backends` |
| `verify-package` | Verify `.fnirsflow.zip` package integrity | `python cli.py verify-package package.fnirsflow.zip` |
| `import-package` | Verify and import an archive for inspection | `python cli.py import-package package.fnirsflow.zip --outdir outputs/imported` |
| `relink-data` | Bind an imported project to external data | `python cli.py relink-data outputs/imported --data-root /path/to/data` |
| `migrate-legacy-bundle` | Migrate an editable schema 1.0 project bundle | `python cli.py migrate-legacy-bundle PROJECT_ID --store-dir PROJECT_STORE` |
| `processed-hb-acceptance` | Write processed-Hb release-acceptance evidence | `python cli.py processed-hb-acceptance outputs/processed --output outputs/processed/acceptance.json` |

Editable `.fnirsflow` projects and their retained revisions contain the complete
imported participant table. Keep them with the study data. For sharing, export
a `.fnirsflow.zip` package, which excludes the original table and its preview.
Review the derived analysis tables and participant identifiers before sharing.

### Vendor-Processed Hb Branch

The Flow-integrated route is available for compiled
projects, package reruns, URI binding, and WebUI/API orchestration.
The `vendor_processed_hb` branch requires eight connected MethodAtoms for
manifest discovery, signal reading, event ingestion, time regularization,
design compilation, first-level fitting, contrast estimation, and derivative
writing. The bundled example also declares ten optional window, feature and
regression operations as a group. Their presence does not imply execution.

```bash
python cli.py validate configs/vendor_processed_hb_flow.json
python cli.py compile configs/vendor_processed_hb_flow.json --outdir outputs/processed
python cli.py discover vendor-processed-hb --outdir outputs/processed --manifest-root /path/to/frozen-inputs --data-root /path/to/signals
python cli.py dry-run outputs/processed --outdir outputs/processed --data-root /path/to/signals
```

Check the eligible count against the study population. Review the model choices
and complete the study-specific thresholds in
`outputs/processed/compiled/processed_hb_preset.json`. Set
`scientific_parameters_frozen` to `true` only after that review. Then run

```bash
python cli.py run outputs/processed --outdir outputs/processed --data-root /path/to/signals
python cli.py processed-hb-acceptance outputs/processed --output outputs/processed/acceptance.json  # compatibility acceptance
```

This route accepts already converted HbO/HbR data. It does not reconstruct or
claim raw intensity, optical density, motion correction, filtering, or MBLL.
The bundled Flow preset is experimental; confirmatory use remains blocked until
all scientific thresholds are explicitly supplied and frozen. See
`docs/specs/vendor_processed_hb_analysis.md`.

`run` supports filters:

```bash
python cli.py run outputs/demo --outdir outputs/demo \
  --data-root /path/to/bids-nirs-dataset \
  --participant-label sub-01 sub-02 \
  --session-label ses-01 \
  --run-label run-01
```

Use one ZIP for reproduction, submission and review. In **Export Package**,
choose the current plan or a completed run. Select **Create ZIP** to review
the exact contents, then **Confirm & Create ZIP**. Import the run ZIP into
a new project to inspect its results, execution record and original workflow
locally in read-only mode. Raw recordings stay outside the ZIP. Use **Relink**
to connect those files before a rerun.

```bash
python cli.py export outputs/demo --outdir outputs/demo
```

Packages default to 10 MiB for both the archive and extracted contents, and
8 MiB per member. For larger derivative tables, set explicit limits and omit
selected members by basename or shell-style pattern (repeat `--exclude-name`):

```bash
python cli.py export outputs/demo --outdir outputs/demo \
  --max-size-mb 300 --max-member-mb 16 \
  --exclude-name first_level_glm_covariance.csv --exclude-name first_level_glm_estimates.csv
```

`manifest.json` records `size_policy` and each `excluded_members` entry with its
source size and `user_excluded` reason. Verification and import apply local defaults as ceilings unless you supply
`--allow-large-package` for a trusted archive. The opt-in honors declared
limits within the absolute archive limits. CSV and TSV local path cells become
portable project or external-data URIs. `portable_path_rewrites.csv` records
each change using a hash and basename. See the [package contents and import
rules](docs/specs/package_profile_spec.md).

---

## AI assistance and external harnesses

In the **WebUI**, use **AI Settings** to import a provider JSON and select a
model. In **Flow**, **AI Assist** creates a reviewable candidate from the
analysis template and optional study-level intent. The local template option
also creates Flow drafts. In **Data → Participants**, the AI-assisted metadata
import suggests role mappings from table headers and a grouping description.
In an Atom's parameter editor, **AI parameter suggestions** previews typed
changes before applying them to the editor. The metadata and parameter
suggestion buttons use the selected external model.

For **Codex, DeepSeek Harness, and Antigravity**, use the
[fnirs-flow harness entry point](docs/specs/fnirs_flow_harness.md). It starts
from the live CLI/API action catalog and follows validation, operator
approval, preview, formal execution and export. A harness that authors a
Flow file can use the [Flow generation guide](ai_flow_generation_guide.md)
for schema context.

The [historical AI draft](configs/ai_draft_task_glm.json) uses Flow 0.2.0.
The legacy `demo_task_flow_v0_2_method_atoms.json` fixture exercises migration
diagnostics for conflicting inputs and is expected to fail compilation.

The [complete Task GLM example](configs/demo_task_glm_real.json) loads through
the legacy importer. Use `generate-flow-draft --scenario task` for a new
Flow 0.4.0 candidate.

## Recommendation System (v1.3.0)

v1.3.0 completes the recommendation system's engineering layer. It provides
candidate generation, scientific eligibility, method-fit and execution-
feasibility checks, deterministic decision policy, immutable decision history,
API/package provenance, WebUI explanations, and explicit user confirmation.
Static rule-based fallback and shadow decisions are available without changing
the Flow analysis path.

The evidence API supports provenance and review, including paginated lineage
with `limit`, `offset`, and `total`. An evidence-driven `best` recommendation
requires verified evidence and passing calibration and holdout gates.
Incomplete evidence appears as `unverified` or `needs_review`. Users can
continue editing and running Flows independently of recommendation status.
See the [evidence pagination contract](docs/specs/fnirs_flow_public_api.md#12-evidence-pagination).

---

## Documentation

- [Documentation index](docs/README.md)
- [Numerical checks and reference data](docs/specs/numerical_reproducibility.md)
- [Public API and CLI contract](docs/specs/fnirs_flow_public_api.md)
- [Native recordings, Hb timing and nested models](docs/specs/native_recordings_and_hb.md)
- [Literature-based ROI decoding with NiMARE](docs/specs/nimare_roi.md)
- [Research MethodAtoms](docs/specs/research_atoms.md)
- [Task GLM acceptance checklist](docs/specs/mvp_task_glm_acceptance_checklist.md)
- [Vendor-processed Hb analysis](docs/specs/vendor_processed_hb_analysis.md)

---

## Execution Path

```text
flow.json
  -> validate (graph validation + adapter compatibility + backend capability checks)
  -> compile (plan.json + execution_dag.json + manifests + backend bindings)
  -> discover (dataset discovery + data_manifest.json)
  -> dry-run (enumerate subject/session/run)
  -> run (MNE-NIRS or Cedalion execution)
      read_run -> optical_density -> QC -> motion_correction -> filtering
      -> MBLL -> design_matrix -> GLM -> contrast -> channel_output -> roi_output
  -> export (reproducibility package)
```

Run execution remains serial by default. For independent, CPU-bound multi-run
workloads, the opt-in process backend is configured with environment variables:

```text
FNIRS_PARALLEL_BACKEND=process
FNIRS_RUN_WORKERS=4
FNIRS_BLAS_THREADS=1
FNIRS_MEMORY_BUDGET_MB=4096
```

The runtime records requested and effective worker/thread budgets in execution
summary and provenance files. Single-run and resource-constrained attempts
fall back to serial before execution starts. Benchmark both modes on the target
machine with `tools/benchmark/run_execution_benchmark.py`; Windows process
startup can make small workloads slower.

The MNE-NIRS SNIRF preprocessing cache lives in the project's
`work/preprocessing-cache/` directory. Set `FNIRS_PREPROCESSING_CACHE=0` to
disable reuse. Step provenance records cache hits and misses.

Set `FNIRS_BACKEND_PYTHON_CEDALION` or `FNIRS_BACKEND_PYTHON_MNE_NIRS` to the
Python executable of a compatible environment. Bound run steps execute in
that environment. Mixed Cedalion and MNE-NIRS Flows require separate
environments, and edges that cross backends require portable values such as
files or numeric arrays.

**Backend selection**:

- **MNE-NIRS** (default): channel-space processing, GLM, and connectivity
  analysis
- **Cedalion** (optional): SNIRF, OD/concentration, channel distances and extinction
  coefficients; DOT, decomposition, simulation and photogrammetry remain experimental

A Flow using both Cedalion and MNE-NIRS requires separate Python environments
and portable values on cross-backend edges. Configure an isolated worker with
the backend Python settings above. The compiler rejects a mixed Flow whose
conflicting profiles resolve to the same environment.

---

## Core Concepts

| Term | Meaning |
|---|---|
| `MethodAtom` | Composable method unit. The running registry combines bundled templates with available local additions. |
| `MethodAtomTemplate` | Reusable MethodAtom blueprint |
| `FlowAtom` | MethodAtom instance inside a Flow |
| `AtomPort` | MethodAtom input/output port |
| `FlowGraph` | Analysis workflow graph built from FlowAtoms and edges |
| `ExecutionPlan` | Executable plan compiled from a FlowGraph |
| `Evidence Store` | Versioned evidence objects with verified lineage and published snapshots |
| `RecommendationDecision` | Versioned, explainable recommendation result with execution status and provenance |
| `Scenario` | Research scenario router for `task`, `resting_state`, `real_world`, `hyperscanning`, `multi_site`, and `machine_learning` |
| `Adapter` | Converter between upstream and downstream MethodAtom inputs and outputs |
| `Cedalion Adapter` | Optional backend for validated SNIRF/OD/concentration and geometry utilities; advanced MethodAtoms require their own contract validation |
| `Reproducibility Package` | Transferable, reproducible analysis package that excludes raw data |

---

## Public Release Scope

The reissued public tree passed 6,137 tests with `python -m pytest` after
[local setup](docs/README.md#one-time-local-setup). Statement and branch
coverage both reached 100% for `fnirs_flow/`, with no failures, errors, skips
or warnings. The [validation notes](CHANGELOG.md#reissue-validation) describe
the browser, package and reference checks.

This repository is a code-oriented public release tree. It includes source code,
the WebUI, tests, schemas, demo configs, public specs, release notes, licenses,
and generated release metadata.

It intentionally excludes non-release research worktables, local datasets,
generated analysis artifacts, reference checkouts, caches, platform metadata,
and submission working files. See the [public sync specification](PUBLIC_SYNC_SPEC.md)
for the file policy and [release manifest](PUBLIC_RELEASE_MANIFEST.json) for hashes.

The public repository has no hosted CI/CD workflows. Maintainers run the local
validation commands in `docs/README.md` and publish verified artifacts manually.

---

## Reference Specifications

- [NIRS-BIDS specification](https://bids-specification.readthedocs.io/en/stable/modality-specific-files/near-infrared-spectroscopy.html)
- [BIDS Extended to fNIRS (Nature 2024)](https://www.nature.com/articles/s41597-024-04136-9)
- [fNIRS data standards (fNIRS.org)](https://fnirs.org/resources/data-analysis/standards/)
- [Best practices for fNIRS publications](https://www.spiedigitallibrary.org/journals/neurophotonics/volume-8/issue-01/012101/Best-practices-for-fNIRS-publications/10.1117/1.NPh.8.1.012101.full)
- [TDDR motion correction](https://pmc.ncbi.nlm.nih.gov/articles/PMC6230489/)
- [Short-channel regression](https://pmc.ncbi.nlm.nih.gov/articles/PMC7523733/)
- [Demographic reporting in fNIRS](https://pmc.ncbi.nlm.nih.gov/articles/PMC10203458/)
- [fNIRS reproducibility (Nature 2025)](https://www.nature.com/articles/s42003-025-08412-1)
- [MNE-NIRS preprocessing examples](https://mne.tools/stable/auto_examples/preprocessing/fnirs_artifact_removal.html)
