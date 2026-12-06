# fnirs-flow v1.3.0 registry/config read-only audit

- Repository: `<REPO_ROOT>` (no git operations performed, no repository files modified)
- Scope (fully read): `registry/presets.py`, `scenarios.py`, `risk_rules.py`, `acquisition_presets.py`, `acquisition_templates.py`, `dependency_profiles.py`, `evidence_config.py`, `evidence_store.py`, `combat_diagnostics.py`
- Method: static review of the source code + running minimal snippets under `<DEV_VENV>/bin/python` (`HOME=$PWD/.tmp/home`), no network access, pytest not run
- Environment: Python 3.12.14; the repository is an editable install

## Summary of findings (by severity)

| # | Severity | Location | Issue |
|---|--------|------|------|
| 1 | High | `scenarios.py:48-53,61-72,365-377` | The scenario required-type vocabulary does not match the real atom_type/template IDs; 4/6 built-in scenarios cannot generate a draft, and scenario validation produces 7 high-severity false positives on a valid flow |
| 2 | High | `dependency_profiles.py:77-82` | The Cedalion profile uses `==1.9.*` / `==2.2.*`; the repository resolver does not support wildcards, so the version is always judged incompatible |
| 3 | Medium-high | `evidence_config.py:132-144,209-216` | `configs/evidence_backed_presets.json` is not packaged into the wheel/sdist; when missing it is silently ignored, and `sequence=[]` overrides the model default, leaving the preprocessing chain empty |
| 4 | Medium | `combat_diagnostics.py:106-121` | biological_covariates are declared but never checked for presence in the manifest; preflight returns ready=True |
| 5 | Medium | `combat_diagnostics.py:66-84` | The check passes as long as any row has a site; rows missing a site are counted as an "unknown" site and can satisfy the minimum sample count |
| 6 | Medium | `evidence_config.py:159-163,255-270,361-367` | Device IDs from PresetLibrary's `*_defaults` silently fall back to the generic configuration (Hitachi gets 760/850 instead of 695/830); the scenario list lacks multi_site, and non-resting scenarios silently get the task GLM |
| 7 | Medium-low | `presets.py:92,146,167` + `ai/draft_generator.py:180` | `applicable_atom_types` mixes atom_type / template ID / scenario labels; the ML and multi-site default presets never actually take effect |
| 8 | Low | `combat_diagnostics.py:82-84,160-161` | Run row count is used in place of subject count; `input_subject_count` actually records the run count (partly "suspected") |
| 9 | Low | `combat_diagnostics.py:70-75,95,98-100` | harmonization RiskItems never set `code`, so the public typed error codes are never produced; severity=medium for 3-4 samples conflicts with the documented high |
| 10 | Low | `evidence_store.py:68,87` | Missing/empty/BOM-prefixed `record_id` breaks record grouping; the CSV `year` is discarded; a missing file silently returns 0 |

---

## 1. The scenario vocabulary does not match the real atom contract (High)

**Location**: `fnirs_flow/registry/scenarios.py:48-53`, `61-72`, `365-377`; consumers `validators.py:37-40`, `ai/draft_generator.py:43-46,163-173`

**Trigger**
- Generate a draft with `generate_draft_flow("task")`, then validate it with `validate_scenario_constraints(flow, "task")` / `validate_flow(flow, "task")`.
- Use the CLI `fnirs-flow generate-flow-draft real_world` or `... multi_site`.
- Validate any actually generated draft through the public validation entry point `validate_flow(flow, scenario_id)`.

**Impact**
- The atom_types of a real draft are `data_import/design/filter/mbll_conversion/first_level_glm`, whereas the scenario requires `dataset_discovery/study_design/event_extraction/filtering/beer_lambert_law/design_matrix/contrast`, so validation inevitably produces 7 high-severity `scenario-missing-atom-*` (4 for resting_state), making scenario validation untrustworthy.
- The `event_reconstruction` required by `real_world` and the `multi_site_harmonization` required by `multi_site` do not exist in the built-in template library, so the draft throws `ValueError` directly; `hyperscanning` / `machine_learning` also throw `ValueError` because their required input ports have no upstream. Yet the CLI help claims that all 6 scenarios are usable.
- The unit tests use only hand-constructed fake nodes such as `atom_type="filtering"`, which masks the problem.

**Minimal fix**
- Unify the required lists to real `atom_type` values (such as `filter`, `mbll_conversion`, `data_import`, `design`), and switch to `template_id` matching when design_matrix/contrast need to be distinguished; or build an explicit alias table at the validation site and match `atom.atom_type` / `atom.template_id` / `atom.operation` together.
- Add templates for real_world / multi_site or move the unavailable entries out of required; add a test asserting that "the output of generate_draft_flow must pass its own scenario validation".

**Key code**
```python
# scenarios.py:50-51 (the old vocabulary is used as atom_type)
if not self.required_atom_types and self.required_node_types:
    self.required_atom_types = list(self.required_node_types)
# scenarios.py:67-68 (atom_type=filtering does not exist in the real library; bandpass_filter's atom_type=filter)
"filtering",
"beer_lambert_law",
```

**Evidence (measured)**
```
task 7 ['scenario-missing-atom-task-dataset_discovery', ..., '...-contrast']
resting_state 4 ['...-dataset_discovery', '...-filtering', '...-beer_lambert_law', '...-connectivity_analysis']
real_world: ValueError ... unavailable required MethodAtom templates: event_reconstruction
multi_site: ValueError ... unavailable required MethodAtom templates: multi_site_harmonization
hyperscanning/machine_learning: ValueError ... requires inputs not available in the built-in draft path
```

---

## 2. Wildcard version specifiers in dependency profiles are judged incompatible by the resolver (High)

**Location**: `fnirs_flow/registry/dependency_profiles.py:77-82`; resolution logic `fnirs_flow/dependencies/resolver.py:249-284`

**Trigger**
- Any atom declares `dependency_profile_id="cedalion-26.5"` and `fnirs-flow deps resolve ...` or `POST /api/projects/{id}/dependencies/resolve` is executed.
- Even when the isolated environment has exactly matching mne 1.9.x / numpy 2.2.x installed.

**Impact**
- For `==1.9.*` / `==2.2.*`, `_check_version_match` throws `ValueError` at `int("9.*")`; after being caught by `except (ValueError, IndexError)` it **fails closed** and always returns `False`.
- Result: mne/numpy are marked `INCOMPATIBLE_VERSION`, the plan is `APPROVAL_REQUIRED`, the environment action suggests "Upgrade ... to ==1.9.*" (the same impossible-to-satisfy specifier), and Cedalion can never reach `SATISFIED/READY_TO_EXECUTE`.
- This defect does not raise an exception; it only shows up in dependency_plan.json and is easily overlooked.

**Minimal fix**
- Switch to PEP 440-parseable ranges: `>=1.9,<1.10`, `>=2.2,<2.3`; or make the resolver use `packaging.specifiers.SpecifierSet` and add `==X.Y.*` tests.
- Also verify the inconsistency between `environment_strategy="isolated_backend_env"` and the resolver checking only the current interpreter environment (suspected design defect: mne 1.12 in the main environment necessarily conflicts with 1.9 in the profile).

**Key code**
```python
PackageRequirement(distribution="mne", import_name="mne", version_specifier="==1.9.*", source="pypi://mne"),
PackageRequirement(distribution="numpy", import_name="numpy", version_specifier="==2.2.*", source="pypi://numpy"),
```

**Evidence (measured)**
```
_check_version_match("1.9.0", "==1.9.*") -> False
_check_version_match("2.2.3", "==2.2.*") -> False
_check_version_match("26.5.1", "==26.5.1") -> True
```

---

## 3. The evidence configuration is not distributed with the package; when missing it silently degrades to an empty preprocessing chain (Medium-high)

**Location**: `fnirs_flow/registry/evidence_config.py:126-144`, `209-216`; packaging configuration `pyproject.toml:117-127`

**Trigger**
- Install from a wheel or sdist (not editable / not run from the repository root), then call `ConfigManager()` (default path `Path(__file__).parent.parent.parent / "configs"`).
- Or pass an explicit non-existent / misspelled `config_dir`.

**Impact**
- `[tool.hatch.build.targets.wheel] packages=["fnirs_flow"]` and the sdist include list do not contain the root-level `configs/`; after installation the default path points to `site-packages/configs` and the file does not exist.
- `_load_presets` silently skips via `if preset_file.exists()`, with no log and no exception, leaving `self._presets={}`.
- `get_preprocessing_config` explicitly passes an empty list via `preset.get("sequence", [])`, overriding the non-empty default of `PreprocessingConfig` and returning `sequence=[]`; a caller scheduling work from this gets "zero preprocessing steps", and QC/analysis/ML all silently use hard-coded defaults, so configuration changes never take effect.
- `test_init_with_default_dir` asserts `_config_dir.exists()`; it passes only in the source tree and does not hold in an installed environment.

**Minimal fix**
- Put the JSON into package resources (cf. `fnirs_flow/resources/presets/vendor_processed_hb_v1.json`) and read it with `importlib.resources.files(...)`; raise an explicit error when the file is missing (or explicitly fall back to the model default, but do not override the default sequence with `[]`).
- Add a test that "ConfigManager can obtain the presets in an installed-package environment".

**Key code**
```python
preset_file = self._config_dir / "evidence_backed_presets.json"
if preset_file.exists():
    with open(preset_file, encoding="utf-8") as f:
        data = json.load(f)
        self._presets = data.get("presets", {})
...
sequence=preset.get("sequence", []),
```

**Evidence (measured)**
```
ConfigManager(config_dir=<empty tmp>).get_preprocessing_config("task").sequence -> []
ConfigManager().get_device_list() -> ['standard_cw_fnirs', 'nirx_nirscout', 'hitachi_etg4000', 'nirx_nirsport']
```
(The second line holds only in the source tree; in a wheel it should be `[]`.)

---

## 4. ComBat preflight does not verify that declared covariates exist (Medium)

**Location**: `fnirs_flow/registry/combat_diagnostics.py:106-121` (documented promise at `44-48`)

**Trigger**
- Call `validate_combat_preflight(manifest, biological_covariates=["age","sex"])`, but no row of `subject_session_runs` has an `age`/`sex` key (or the values are empty).
- The production path `group_executor.py:366-380` also passes covariate names derived from the role map straight through.

**Impact**
- The code only echoes the passed-in list into `covariate_summary` and never inspects the run dictionaries; `ready` is determined only by fatal items, so it returns `ready=True`.
- Downstream ComBat believes age/sex must be preserved, but the data does not contain them; the result is either an error at the harmonization stage or a silent loss of covariates, making preflight's "Biological covariates are declared" check vacuous.

**Minimal fix**
- For each covariate, check whether all runs (or at least those with a site) contain a non-empty value; when missing, append a high/fatal `RiskItem` (e.g. `combat-missing-covariate-<name>`) and set `ready=False` (or at least high + ready=False, per product policy).

**Key code**
```python
result.covariate_summary = {
    "declared_covariates": biological_covariates,
    "n_covariates": len(biological_covariates),
}
if not biological_covariates:  # only checks that the list is non-empty, does not check the runs
```

**Evidence (measured)**
```
runs = [{"subject": f"sub-{i:02d}", "site": "site_A"} for i in range(6)]
validate_combat_preflight(..., biological_covariates=["age","sex"])
-> ready=True, covariate_summary={'declared_covariates': ['age','sex'], ...}
```

---

## 5. Rows missing a site are treated as an "unknown" site and pass preflight (Medium)

**Location**: `fnirs_flow/registry/combat_diagnostics.py:66-84` (see also the group handling at `128`)

**Trigger**
- Only some rows in the manifest contain the `site` field (`has_site = any(...)` alone passes), or the site value is present but is an empty string/None.
- The number of missing rows is ≥ `min_samples_per_site` (default 5).

**Impact**
- Rows missing a site are counted as a site named `"unknown"` (empty strings/None also become separate sites), preflight still returns `ready=True`, and as long as unknown ≥ 5 there is not even a few-samples risk.
- Downstream ComBat harmonizes these "unknown sites" as if they were a real site, contaminating the site-effect estimate, and the diagnostics report counts unknown as a site.

**Minimal fix**
- Make "every run must have a non-empty site" a hard requirement: if missing, emit fatal `harmonization-site-missing` and return; do not treat a default value as a site.
- If unknown sites need to be tallied, count them separately in `missing_site_runs` and keep them out of site_counts.

**Key code**
```python
has_site = any(site_field in run for run in runs)   # any, not all
...
site = run.get(site_field, "unknown")
site_counts[site] = site_counts.get(site, 0) + 1
```

**Evidence (measured)**
```
5 rows with site=A + 7 rows without site -> ready=True,
site_summary={'n_sites': 2, 'site_counts': {'A': 5, 'unknown': 7}, 'total_runs': 12}
```

---

## 6. evidence_config's device/scenario vocabularies are disconnected from the registry; unknown keys silently fall back (Medium)

**Location**: `fnirs_flow/registry/evidence_config.py:159-163`, `255-270`, `352-367`

**Trigger**
- Call `get_acquisition_config(device="hitachi_etg4000_defaults")` / `"nirx_nirscout_defaults"` / `"shimadzu_omm_defaults"` using the IDs exposed by `PresetLibrary`.
- Call `get_acquisition_config(device=<misspelled name>)`.
- Query `get_scenario_list()` or `get_analysis_config("multi_site"|"hyperscanning"|"machine_learning")`.

**Impact**
- The keys in `configs/evidence_backed_presets.json` are `nirx_nirscout` / `hitachi_etg4000`, whereas the preset_ids in `presets.py:420-448` are `nirx_nirscout_defaults` / `hitachi_etg4000_defaults` / `shimadzu_omm_defaults`; all three fall through to the `standard_cw_fnirs` fallback.
- Measured: Hitachi returns `wavelengths_nm=[760,850]` (should be 695/830), `device_brand_model=""`, and the distances default to 30/8 mm; Shimadzu's 780/805/830 and three-wavelength information are lost, and `source_detector_distance_mm=None` is replaced by 30 — that is, it "silently produces plausible-looking but wrong acquisition metadata", which then reaches reports/downstream MBLL.
- `get_scenario_list()` returns only 5 scenarios, omitting `multi_site`; `get_analysis_config` has only the resting_state and task branches, so multi_site/hyperscanning/machine_learning silently receive the task GLM parameters, while the `hyperscanning.standard_config` already defined in the config file has no access path at all.

**Minimal fix**
- Use `PresetLibrary` / `ScenarioRegistry` as the single source of truth, establish an ID alias mapping (e.g. `*_defaults` → canonical key), and raise `ValueError` for unknown device/scenario instead of falling back.
- Generate `get_scenario_list` from ScenarioRegistry; add the analysis branches for hyperscanning/multi_site or reject them explicitly.

**Key code**
```python
preset = acq_presets.get(device)
if preset is None:
    preset = get_builtin_acquisition_preset(device)
if preset is None:
    preset = acq_presets.get("standard_cw_fnirs", {})  # silent fallback
```

**Evidence (measured)**
```
hitachi_etg4000_defaults -> '' [760, 850] 30 8
shimadzu_omm_defaults    -> '' [760, 850] 30 8
get_scenario_list() -> ['task','resting_state','hyperscanning','machine_learning','real_world']
```

---

## 7. A preset's applicable_atom_types mixes three vocabularies, so the default presets are effectively inert (Medium-low)

**Location**: `fnirs_flow/registry/presets.py:21`, `92`, `146`, `167`, `221`, `337`, `417`; application logic `fnirs_flow/ai/draft_generator.py:178-181`

**Trigger**
- Match presets by real atom_type (`filter`, `signal_qc`, `ml_classification`, `resting_connectivity`) or by template ID.
- Check whether the default presets are applied when using `generate_draft_flow("machine_learning")`/`"multi_site"`.

**Impact**
- The `applicable_atom_types` values belong to three different vocabularies: atom_type (`motion_correction`, `short_channel_regression`), template ID (`bad_channel_detection`, `site_level_qc`, `design_matrix`, `connectivity_analysis`), and scenario plan labels (`filtering`, `multi_site_harmonization`).
- Result: `ml_leakage_safe` (target `cross_validation`) does not match `ml_model` in the generated plan; the `multi_site_harmonization` targeted by 3 multi_site presets does not exist in the built-in library, and the `site_level_qc` targeted by `site_qc_strict` is a template ID rather than an atom_type (the actual atom_type is `signal_qc`), so all default presets for multi-site scenarios are inert (the multi-site scenario itself also fails to generate); `filtering` works only by accident because draft_generator uses scenario labels as keys — matching on the real atom_type=`filter` fails for all of them.
- When users/the UI filter available presets by a node's atom_type, they get an empty list, but no error is reported.

**Minimal fix**
- Add two explicit groups, `applicable_template_ids` / `applicable_atom_types`, to presets, or map everything onto a single canonical vocabulary (atom_type); add tests asserting that every entry in `scenario.default_presets` matches at least one generated node and every preset matches at least one built-in template.

**Key code**
```python
applicable_atom_types: list[str] = Field(default_factory=list)
...
applicable_atom_types=["filtering"],          # the actual atom_type is filter
applicable_atom_types=["cross_validation"],   # the plan label is ml_model
applicable_atom_types=["multi_site_harmonization"],  # no built-in template has this atom_type
```

**Evidence (measured)**
- `ml_leakage_safe` was not applied by the ML draft (the generated `ml_model` configuration comes from the template defaults).
- The preset targets of the multi_site scenario (3 × `multi_site_harmonization`, 1 × `site_level_qc`) are all non-built-in atom_types (there is no `multi_site_harmonization` in `create_builtin_library()`; `signal_qc` is the atom_type for site-level QC).

---

## 8. ComBat uses run row count in place of subject count, and output field naming is inconsistent (Low, partly suspected)

**Location**: `fnirs_flow/registry/combat_diagnostics.py:82-84`, `86-90`, `160-161`

**Trigger**
- Pass `subject_session_runs` directly in `DataManifest` form (one row per run, the same subject may have multiple sessions/runs); this is exactly what the documentation describes.
- The production path `group_executor` passes a projection of the participant table (usually one row per subject), so the issue may not manifest on the production path (marked "suspected").

**Impact**
- `count` accumulates by run rows, so 6 runs from the same subject let a site with only 1 subject pass `min_samples_per_site=5`; the per-site sample-size premise of ComBat is overestimated.
- `generate_combat_output_manifest` writes `site_summary["total_runs"]` into `input_subject_count`; even with correct input this is a metadata error of "run count masquerading as subject count".

**Minimal fix**
- De-duplicate counts from run records by `subject` (or a `subject+session` policy); have `ComBatOutputManifest` also record `input_run_count`, with `input_subject_count` using the de-duplicated subject count.

**Key code**
```python
site = run.get(site_field, "unknown")
site_counts[site] = site_counts.get(site, 0) + 1
...
input_subject_count=preflight.site_summary.get("total_runs", 0),
```

**Evidence (measured)**
```
All 6 rows are subject="sub-01", site="A"
-> ready=True, site_counts={'A': 6}
generate_combat_output_manifest(...).input_subject_count -> 6
```

---

## 9. ComBat risk items do not set typed codes, and severity is inconsistent with the public contract (Low)

**Location**: `fnirs_flow/registry/combat_diagnostics.py:69-75`, `95`, `98-100`, `113-116`, `135-139`; contract `fnirs_flow/validation/error_codes.py:45-47,93-95` (public docs `docs/specs/fnirs_flow_public_api.md:213-215`)

**Trigger**
- Any time a ComBat preflight risk is produced, consume it by `RiskItem.code` (API/report/UI filtering).
- When a site has only 3-4 samples.

**Impact**
- The public typed error codes define `harmonization-site-missing`(fatal), `harmonization-site-confounded`(high), `harmonization-insufficient-samples`(high), but none of the RiskItems created by combat_diagnostics pass `code`, so these codes are never produced in production; the front end/downstream can only see the self-invented `combat-*` risk_ids.
- With 3-4 samples the local severity is `medium`, while `harmonization-insufficient-samples` in the contract is `high` — two severities for the same condition.

**Minimal fix**
- Set `code=ErrorCode.HARMONIZATION_*.value` on the four kinds of RiskItem and derive severity from the `ERROR_CODE_SEVERITY` mapping; add tests asserting code/severity.

**Key code**
```python
RiskItem(
    risk_id="combat-no-site-field",
    severity="fatal",
    domain="harmonization",
    message=...,   # no code=
)
```

---

## 10. legacy EvidenceStore CSV reading: record grouping/year/missing-file handling (Low)

**Location**: `fnirs_flow/registry/evidence_store.py:59-87` (`EvidenceRecord.year` at `26-31`)

**Trigger**
- The CSV's `record_id` column is missing, is an empty string, or the file has a UTF-8 BOM (Excel export).
- The CSV contains a `year` column.
- A non-existent path is passed in.

**Impact**
- Missing column/BOM: `row.get("record_id", f"rec-{count}")` generates a different `rec-N` for each row, splitting the same paper into multiple records; empty string: all rows are grouped into a single record with `record_id=""`. Neither case warns.
- `year` is never written into `EvidenceRecord`, so it is always 0 after reading; this is inconsistent with the handling in `evidence/migration.py:100`.
- A non-existent path simply does `return 0`, so callers cannot distinguish "empty file" from "wrong path".

**Minimal fix**
- Open with `utf-8-sig`; require the `record_id` column to exist (or use a fixed fallback value to preserve grouping); include `year` in the rec dict with int validation; when the file is missing, raise `FileNotFoundError` or return a structured error depending on the calling context.
- Note: this class has no production callers in the repository (tests only), so the impact is limited.

**Key code**
```python
rid = row.get("record_id", f"rec-{count}")   # differs per row when the column is missing
...
for rec in grouped.values():
    self._records.append(EvidenceRecord(**rec))  # rec does not contain year
```

**Evidence (measured)**
```
With BOM, record_id empty -> [('rec-0', 1 item), ('rec-1', 1 item)]
Without BOM, record_id empty -> [('', 2 items)]
```

---

## Additional observations not included in the 10 items

1. **Out of scope but severe**: the `COMBAT_HARMONIZATION` template at `fnirs_flow/registry/node_templates.py:1768-1771` declares `atom_type` as `"short_channel_regression"` (only the operation is `combat_harmonization`). This makes multi-site harmonization be treated as short-channel regression in atom_type semantics, scenario matching, and UI grouping; it compounds the multi_site problems in findings 1/7. Recommended to forward to the node_templates owner as a separate defect.
2. `risk_rules.py`: `BUILTIN_RISK_RULES` has no consumers anywhere in the repository (only tests count it), so the thresholds/messages are never rendered; the rule_ids are inconsistent with the public codes in `validation/error_codes.py` (`qc-sci-threshold` vs `qc-sci-below-threshold`, `design-no-contrasts` vs `flow-missing-contrasts`), and the `qc-sd-distance` template uses meters while evidence_config uses millimeters. This is "defined in the registry but not wired up" and is not counted as a formal item.
3. `presets.py:99-100,128`: `short_channel_regression.regression_method` and `real_world_qc.motion_threshold` have no corresponding parameters in the executor (`builtin_handlers.py:146` reads `method`), so manually applying the preset silently has no effect.
4. `evidence_config.py:341-350`: `get_motion_correction_info()` returns the internal `methods` list reference directly, so in-place modification by a caller contaminates later reads; `get_qc_config` never passes `max_bad_channel_percentage`.
5. `evidence_config.py:137`: a failing `json.load` throws directly (acceptable), but there is no `schema_version` validation, so wrong field types turn into `AttributeError` at the `.get` calls.
6. `dependency_profiles.py:39-44`: the `get_by_backend` docstring says "latest profile", but it actually returns the first-registered entry; currently there is only one profile per backend, so there is no impact yet, but with multiple versions in the future it will pick the old one (suspected).
7. `evidence_store.py:39-43`: `add()` raises to implement "read-only", but `load_from_csv` can still append repeatedly with no de-duplication; `all()` returns references to the record objects (which callers can modify in place). The class has no production callers, so the impact is low.

## Verification record

- Scenarios: called `generate_draft_flow` for each of the 6 scenarios; after generating task/resting_state, counted with `load_canonical_flow` + `validate_scenario_constraints`.
- Dependencies: called `DependencyResolver._check_version_match` on each of the 6 specifiers in the profile.
- Configuration: constructed `ConfigManager` with an empty temporary directory to verify the missing-file path; used the repository `configs` to verify device/scenario resolution.
- ComBat: used 3 minimal manifests to verify missing covariates, partially missing sites, and multiple runs from the same subject.
- EvidenceStore: verified grouping with 3 kinds of CSV: BOM / empty record_id / missing column.
- No repository files were written throughout (except this report); no network access, no pytest run, no git commands executed.

## Limitations

- `ConfigManager`, `EvidenceStore`, and `RiskRuleLibrary` have no production callers in the repository, so their defects mainly affect public API / installed-package users, and severity is discounted accordingly.
- Executors/adapters outside the scope were not audited; the "resolver checks only the main environment rather than the isolated backend env" point from finding 2 and the "combat_harmonization atom_type misspelled" point from finding 1 are only related leads and were not verified in depth.
- "Suspected" is explicitly marked: the sample-size overestimate in finding 8 holds only when input is passed directly in DataManifest form; the production group path uses a participant table projection.
