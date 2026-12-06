# fnirs-flow

GUI-enabled fNIRS analysis toolbox and reproducibility framework. fnirs-flow
uses Flow graphs to orchestrate preprocessing, validation, execution, and
reproducibility workflows with an MNE-NIRS execution backend.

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

**v1.3.0** | Python 3.10+

Public source sync: 2026-12-06. Changes since v1.3.0 are listed under
`Unreleased` in the [changelog](CHANGELOG.md).

---

## Quick Start

### Installation

```bash
# Basic installation for core models and validation
pip install -e .

# Full installation with MNE-NIRS execution, API, and ML support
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
must read the saved Flow before their first update; see the migration example
in `docs/specs/fnirs_flow_public_api.md`.

fnirs-flow uses a lazy-loading architecture. Backends load only when needed:

| Scenario | Behavior |
|---|---|
| Import library or browse MethodAtoms | Does not load any backend (MNE/Cedalion) |
| Compile a Flow | Does not load backends; reads metadata only |
| Execute an MNE MethodAtom | Loads MNE-NIRS on demand |
| Execute a Cedalion MethodAtom | Loads Cedalion on demand |
| Cedalion is not installed | Returns a structured error; does not fall back to MNE and does not auto-install |

**Performance baseline**:

- Startup time for importing core modules: < 0.5s
- `describe()` / `is_available()` calls: < 0.1ms; 100 calls < 4ms
- Memory overhead increases only when a backend is imported

**Check backend status**:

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

### Start the WebUI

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
cd webui && npm install && npm run dev               # Frontend :5173
```

**CLI parameters**:

- `--port PORT`: set the port; default is 8000
- `--host HOST`: set the bind address; default is 127.0.0.1
- `--dev`: enable development mode with frontend hot reload

---

## Guided task analysis

Use **Analyze my data** in the local WebUI for a standard BIDS-NIRS task
dataset with SNIRF recordings and matching `events.tsv` files. **Run the
example** uses the [public finger-tapping dataset](https://doi.org/10.5281/zenodo.5529797).
Download and extract the dataset, then select its root as the project data
folder. The guided path uses the MNE-NIRS environment.

Find recordings, choose the contrast and short-channel regression, then
select **Save and check task**. Review the effective model and recording scope,
enter the approving researcher's name, and select **Confirm analysis plan**.
**Run recording preview** produces first-level results for one recording.
After reviewing it, select **Run confirmed analysis** to run the approved
batch. **Export formal run package** saves a verified package tied to that
run. **Open expert Flow** shows the saved configuration and its MethodAtoms.

With the local WebUI server running, `python cli.py task actions` lists the
same actions available to API clients. Run an action with its JSON arguments
from a file or standard input. For a project started in WebUI, use its project
ID and the formal run's ID to export the same verified package.

```bash
printf '%s\n' '{"run_id":"RUN_ID"}' | python cli.py task export_formal --project-id PROJECT_ID --input -
```

To free space in a long-running project, select a completed run in **Export
Package** and choose **Archive run evidence**, or invoke the matching action.

```bash
printf '%s\n' '{"attempt_id":"RUN_ID"}' | python cli.py task archive_formal --project-id PROJECT_ID --input -
```

Keep the returned archive file with the project when moving it to another
installation. Put it in that installation's `.run_archives` directory under
the project store. The original run ID still selects the same evidence.

Use `--api-url` when the local server uses a port other than 8000. The CLI
uses `FNIRS_API_KEY` when the server requires an API key. Action results are
JSON. Keep an idempotency key when submitting a preview or formal run so
`recover_submission` can look up the same attempt after a lost response.

Set `FNIRS_GUIDED_TASK=0` when launching the server to disable the guided
entry points. Existing projects and their formal run interfaces remain
available.

---

## CLI Reference

| Command | Purpose | Example |
|---|---|---|
| `validate` | Validate a flow JSON file | `python cli.py validate configs/demo_task_glm_real.json` |
| `compile` | Compile a flow into plan, DAG, and manifests | `python cli.py compile configs/demo_task_glm_real.json --outdir outputs/demo` |
| `discover` | Discover and register public datasets | `python cli.py discover bids-nirs-tapping --outdir outputs/demo --data-root /path/to/bids-nirs-dataset` |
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
| `processed-hb-acceptance` | Write processed-Hb release-acceptance evidence | `python cli.py processed-hb-acceptance outputs/processed --output outputs/processed/acceptance.json` |

### Vendor-Processed Hb Branch

The Flow-integrated route is available for compiled
projects, package reruns, URI binding, and WebUI/API orchestration.
`vendor_processed_hb` is a data branch, not one MethodAtom. Its example flow is
composed from eight generic MethodAtoms for manifest discovery, signal reading,
event ingestion, time regularization, design compilation, first-level fitting,
contrast estimation, and derivative writing.

```bash
python cli.py validate configs/vendor_processed_hb_flow.json
python cli.py compile configs/vendor_processed_hb_flow.json --outdir outputs/processed
python cli.py discover vendor-processed-hb --outdir outputs/processed --manifest-root /path/to/frozen-inputs
python cli.py dry-run outputs/processed --outdir outputs/processed
python cli.py run outputs/processed --outdir outputs/processed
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

`export` supports three profiles:

```bash
python cli.py export outputs/demo --outdir outputs/demo --profile reproducibility_package
python cli.py export outputs/demo --outdir outputs/demo --profile submission_package
python cli.py export outputs/demo --outdir outputs/demo --profile reviewer_package
```

Packages default to 10 MiB for both the archive and extracted contents, and
8 MiB per member. For larger derivative tables, set explicit limits and omit
selected members by basename or shell-style pattern (repeat `--exclude-name`):

```bash
python cli.py export outputs/demo --outdir outputs/demo --profile reproducibility_package \
  --max-size-mb 300 --max-member-mb 16 \
  --exclude-name first_level_glm_covariance.csv --exclude-name first_level_glm_estimates.csv
```

`manifest.json` records `size_policy` and each `excluded_members` entry with its
source size and `user_excluded` reason. Verification and import enforce the
declared limits; older packages retain the defaults. An 8 GiB absolute limit,
the extracted-size limit, and compression-ratio protection still apply.
CSV and TSV local path cells become portable project or external-data URIs;
`portable_path_rewrites.csv` records each change using a hash and basename.

---

## Generative AI Integration

The root-level `ai_flow_generation_guide.md` defines prompt context for AI
systems. Provide that document as model context with a research description, and
the AI can generate a candidate `flow.json` analysis plan.

- AI outputs candidate FlowGraph JSON only, not executable code.
- The guide defines input fields such as research objective, data format,
  conditions, contrasts, and output schema.
- It includes 10 hard rules, including no validation bypass, no fabricated
  citations, and no PHI or private paths.
- Generated flows must still pass `validate_flow()` before execution.

**Usage**: provide the guide as a system prompt or context, attach your research
description, and ask the AI to output `flow.json`.

Example AI draft: `configs/ai_draft_task_glm.json`, a task GLM analysis plan
with `ai_generation` metadata and `requires_user_confirmation` items.

Related documents:

- Generation guide: `ai_flow_generation_guide.md`
- Example Flow: `configs/ai_draft_task_glm.json`
- Public API spec: `docs/specs/fnirs_flow_public_api.md`

## Recommendation System (v1.3.0)

v1.3.0 completes the recommendation system's engineering layer. It provides
candidate generation, scientific eligibility, method-fit and execution-
feasibility checks, deterministic decision policy, immutable decision history,
API/package provenance, WebUI explanations, and explicit user confirmation.
Static rule-based fallback and shadow decisions are available without changing
the Flow analysis path.

The evidence system is a separate follow-up workstream. Evidence inventory,
claim review, calibration, holdout evaluation, and evidence-driven ranking are
not represented as completed scientific validation in this release. Until that
work is supplied and passes its gates, evidence-driven `best` recommendations
remain disabled; missing evidence is shown as `unverified` or `needs_review` and
does not block Flow editing, validation, compilation, or execution.

---

## Documentation

- `docs/README.md` is the public documentation index.
- `docs/specs/` contains the stable public contracts.
- `docs/specs/vendor_processed_hb_analysis.md` defines the generic processed-Hb branch.
- Compatibility aliases such as `FlowNode`, `NodeTemplate`, and `NodeLibrary` are kept only for older flows and migration paths.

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

**Backend selection**:

- **MNE-NIRS** (default): channel-space processing, GLM, and connectivity
  analysis
- **Cedalion** (optional): SNIRF, OD/concentration, channel distances and extinction
  coefficients; DOT, decomposition, simulation and photogrammetry remain experimental

**Backend compatibility**: Cedalion 26.5.1 pins MNE 1.9.x; the current MNE-NIRS
profile requires MNE >=1.12.1. Install and run these profiles in separate Python
environments. A Flow combining both profiles is blocked with a version-conflict
message because the runtime does not switch Python environments between nodes.

---

## Core Concepts

| Term | Meaning |
|---|---|
| `MethodAtom` | Smallest composable method unit at literature or methodology granularity. The current library contains 113 templates. |
| `MethodAtomTemplate` | Reusable MethodAtom blueprint |
| `FlowAtom` | MethodAtom instance inside a Flow |
| `AtomPort` | MethodAtom input/output port |
| `FlowGraph` | Analysis workflow graph built from FlowAtoms and edges |
| `ExecutionPlan` | Executable plan compiled from a FlowGraph |
| `Evidence Store` | Structured storage for extracted literature evidence; evidence-system development continues after v1.3.0 |
| `RecommendationDecision` | Versioned, explainable recommendation result with execution status and provenance |
| `Scenario` | Research scenario router for `task`, `resting_state`, `real_world`, `hyperscanning`, and `machine_learning` |
| `Adapter` | Converter between upstream and downstream MethodAtom inputs and outputs |
| `Cedalion Adapter` | Optional backend for validated SNIRF/OD/concentration and geometry utilities; advanced MethodAtoms require their own contract validation |
| `Reproducibility Package` | Transferable, reproducible analysis package that excludes raw data |

---

## Public Release Scope

This repository is a code-oriented public release tree. It includes source code,
the WebUI, tests, schemas, demo configs, public specs, release notes, licenses,
and generated release metadata.

It intentionally excludes non-release research worktables, local datasets,
generated analysis artifacts, reference checkouts, caches, platform metadata,
and submission working files. See `PUBLIC_SYNC_SPEC.md` for the published-file
policy and checks, and `PUBLIC_RELEASE_MANIFEST.json` for file hashes.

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
