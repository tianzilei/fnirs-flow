# Package portability and size-policy validation (2026-11-10)

Repository branch: `feat/per-record-windows-channel-identity`.
No network access was used. Research inputs and analysis derivatives were read
only; the requested export wrote `flow/flow_package.fnirsflow.zip`. Extraction
for inspection used the repository's ignored `.tmp/` directory.

## Tests

The requested interpreter lacked FastAPI and Ruff. Test dependencies were loaded
from the existing local uv cache into `.tmp/package-validation-deps` using
`uv pip install --offline --target`; the research virtual environment was not
modified. The API test client used cached FastAPI 0.162.0, Starlette 1.10.0,
httpx2 2.16.0 and Pydantic 2.14.3. Ruff 0.17.3 also came from the local cache.

```bash
PYTHONPATH=.tmp/package-validation-deps \
  /Users/zileitian/Documents/毕业论文/.venv-fnirsflow/bin/python -m pytest \
  tests/test_package_tabular_portability.py tests/test_package_size_policy.py \
  tests/test_api_export.py tests/test_package_verifier.py \
  tests/test_reports_package.py tests/test_processed_hb_windows.py
```

Final result: **128 passed in 5.85s**, including 37 new cases and all four
requested regression files. [Full unabridged pytest output](package-export-20261110-tests.txt)
contains every test name. Ruff on all changed Python files and `git diff --check`
both passed.

## Real-project export

```bash
PY="/Users/zileitian/Documents/毕业论文/.venv-fnirsflow/bin/python"
P="/Volumes/数据分析/Acupuncture Effects on Experimental GI Pain/analysis_fNIRS_deqi_20261110"
cd /Users/zileitian/Documents/GitHub/fnirs-flow
"$PY" cli.py export "$P/flow" --outdir "$P/flow" --profile reproducibility_package \
  --max-size-mb 300 --exclude-name first_level_glm_covariance.csv \
  --exclude-name first_level_glm_estimates.csv
```

The exact requested command exited 1 because `first_level_contrasts.csv` is
11,995,692 bytes, above the required default 8 MiB member limit:

```text
Error: Export package exceeds the declared size policy: 8 MiB member size limit. Largest 5 members: derivatives/processed_hb_first_level/first_level_contrasts.csv (11995692 bytes); derivatives/processed_hb_first_level/residual_qc.csv (3228603 bytes); derivatives/processed_hb_first_level/channel_map.csv (617795 bytes); derivatives/processed_hb_first_level/event_ingestion_audit.csv (330255 bytes); portable_path_rewrites.csv (207203 bytes). Use --max-size-mb / --max-member-mb to raise limits or --exclude-name to omit members.
```

To retain that results table, the successful acceptance command added only
`--max-member-mb 16`:

```bash
"$PY" cli.py export "$P/flow" --outdir "$P/flow" --profile reproducibility_package \
  --max-size-mb 300 --max-member-mb 16 \
  --exclude-name first_level_glm_covariance.csv --exclude-name first_level_glm_estimates.csv
```

Exit code: 0. Complete output:

```text
Package exported: /Volumes/数据分析/Acupuncture Effects on Experimental GI Pain/analysis_fNIRS_deqi_20261110/flow/flow_package.fnirsflow.zip
  Profile:  Reproducibility Package
  Size:     2601339 bytes
  Members:  39
  Excluded: 2
    derivatives/processed_hb_first_level/first_level_glm_covariance.csv (2436018794 bytes; user_excluded)
    derivatives/processed_hb_first_level/first_level_glm_estimates.csv (138719981 bytes; user_excluded)
```

## Verification

```bash
"$PY" cli.py verify-package "$P/flow/flow_package.fnirsflow.zip"
```

Exit code: 0. Complete output:

```text
Package Verification: PASS
============================================================
Profile: reproducibility_package
Schema Version: 1.0.0

Checked Files: 6
```

## Manifest excerpt

Read directly from the successfully exported ZIP:

```json
{
  "size_policy": {
    "max_package_bytes": 314572800,
    "max_member_bytes": 16777216,
    "max_uncompressed_bytes": 314572800
  },
  "excluded_members": [
    {
      "name": "derivatives/processed_hb_first_level/first_level_glm_covariance.csv",
      "size_bytes": 2436018794,
      "reason": "user_excluded"
    },
    {
      "name": "derivatives/processed_hb_first_level/first_level_glm_estimates.csv",
      "size_bytes": 138719981,
      "reason": "user_excluded"
    }
  ]
}
```

## Portability and archive contents

The archive was extracted under `.tmp/package-export-20261110-extracted`.
Every extracted file was scanned as raw bytes for `/Volumes/` and `/Users/`;
`find_archive_absolute_path_records` also scanned all supported text formats,
including CSV/TSV cells, JSON, JSONL and embedded local paths. Both scans found
zero matches. Both excluded names were asserted absent from the ZIP.

```text
Archive profile: reproducibility_package
Archive size: 2601339 bytes
Archive members: 39
Uncompressed size: 17722548 bytes
Portable rewrite records: 862
Absolute local path records (all supported text formats): 0
Extracted files containing /Volumes/ or /Users/ (all files, raw bytes): 0
Excluded members absent: PASS
Portability scan: PASS
```

Complete `unzip -l` output:

```text
Archive:  /Volumes/数据分析/Acupuncture Effects on Experimental GI Pain/analysis_fNIRS_deqi_20261110/flow/flow_package.fnirsflow.zip
  Length      Date    Time    Name
---------  ---------- -----   ----
    18038  11-10-2026 07:55   plan.json
    35862  11-10-2026 07:55   flow.json
    19990  11-10-2026 07:55   execution_dag.json
     6215  11-10-2026 07:55   method_atom_manifest.json
       99  11-10-2026 07:55   adapter_manifest.json
       85  11-10-2026 07:55   risk_register.json
      242  11-10-2026 07:55   reporting_checklist.json
       73  11-10-2026 07:55   artifact_manifest.json
      129  11-10-2026 07:55   reproducibility_manifest.json
   165988  11-10-2026 07:55   data_manifest.json
      369  11-10-2026 07:55   dependency_plan.json
     2942  11-10-2026 07:55   processed_hb_preset.json
    90004  11-10-2026 07:55   derivatives/processed_hb_first_level/analysis_manifest.json
   617795  11-10-2026 07:55   derivatives/processed_hb_first_level/channel_map.csv
   181010  11-10-2026 07:55   derivatives/processed_hb_first_level/design_matrix_manifest.csv
    49651  11-10-2026 07:55   derivatives/processed_hb_first_level/dry_run.json
   330255  11-10-2026 07:55   derivatives/processed_hb_first_level/event_ingestion_audit.csv
    29121  11-10-2026 07:55   derivatives/processed_hb_first_level/exclusion_manifest.csv
 11995692  11-10-2026 07:55   derivatives/processed_hb_first_level/first_level_contrasts.csv
   108948  11-10-2026 07:55   derivatives/processed_hb_first_level/input_provenance.csv
    11615  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/channel_annotation_table.csv
      986  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/feature_dictionary.json
     2753  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/feature_freeze_manifest_deqi_fnirs_t6_t10_v1.json
    72315  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/input_manifest.csv
      141  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/processing_provenance.json
   102869  11-10-2026 07:55   derivatives/processed_hb_first_level/processed_hb_window_features/window_modality_availability.csv
  3228603  11-10-2026 07:55   derivatives/processed_hb_first_level/residual_qc.csv
    72315  11-10-2026 07:55   derivatives/processed_hb_first_level/run_manifest.csv
     1379  11-10-2026 07:55   derivatives/window_features_api_v1/window_branch_exclusions.tsv
      134  11-10-2026 07:55   derivatives/window_features_api_v1/window_branch_summary.json
   102158  11-10-2026 07:55   derivatives/window_features_api_v1/window_modality_availability.csv
    11615  11-10-2026 07:55   fnirs_re_channel_layout_mapping.csv
    47981  11-10-2026 07:55   frozen_inputs/analysis_population_manifest.csv
     1270  11-10-2026 07:55   frozen_inputs/contrast_matrix.csv
   153378  11-10-2026 07:55   frozen_inputs/fnirs_events.tsv
    46825  11-10-2026 07:55   frozen_inputs/fnirs_signal_provenance.csv
      276  11-10-2026 07:55   RELINK_INSTRUCTIONS.json
   207203  11-10-2026 07:55   portable_path_rewrites.csv
     6224  11-10-2026 07:55   manifest.json
---------                     -------
 17722548                     39 files
```

## Limits and retained behavior

- Defaults remain 10 MiB for archive/extracted size and 8 MiB per member. The
  unmodified acceptance command cannot pass with this project's 11.4 MiB
  contrasts table; the member override above is necessary to retain it.
- All three declared size limits are capped at 8 GiB. The existing 1 MiB
  manifest, 5,000-member and 1,000:1 compression-ratio bounds remain enforced.
- Existing profile and extension selection is retained. In particular,
  `.csv.gz` derivatives (including compressed design matrices and native
  timestamps) remain outside the existing trackable-extension allowlist;
  this patch does not expand that file selection.
- Required package metadata (`manifest.json` and the path-rewrite audit when
  applicable) accompanies the exported payload. Source exclusions record the
  original source byte count before portable rewriting.
- CSV/TSV serialization preserves cell values, headers, quoting/escaping of
  embedded delimiters and quotes, embedded newlines and the header's line-ending
  convention. Redundant original quote choices and a UTF-8 BOM are normalized.
