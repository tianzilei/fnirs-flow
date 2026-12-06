# registry-lib read-only audit (fnirs-flow v1.3.0)

Scope: `methodatom_library.py`, `local_atoms.py`, `atom_templates.py`, `node_templates.py`, `node_library.py`, `methods.py`, `validators.py`, plus spot checks of `fnirs_flow/registry/methodatom_lib/`.
Method: full-text reading + read-only Python snippet reproduction; no other repository files were modified, pytest was not run, and no network access was used.

Data spot check: `method_atoms.csv` has 28 columns/114 rows, no duplicate `atom_id`, no extra/missing columns; `atom_evidence_links.csv` has 3222 rows, fully covers 114 atoms, and has no dangling `method_atom` links. The main defects are in the loading, registration, and validation logic.

---

## 1. [Critical] The 10 v1.3.0 templates are entirely discarded when the registry is rebuilt

**Location**: `fnirs_flow/registry/node_templates.py:2326` (defined at `2157-2310`, first added by `2312-2322`)

**Trigger**: importing `node_templates`, calling `create_builtin_library()`, or requesting `/api/atom-templates`.

**Impact**: `discover_method_atom_templates(globals())` only collects top-level `MethodAtomTemplate` instances in the module and ignores list containers (`node_library.py:311-334`). The 10 objects in `PROCESSED_HB_V130_TEMPLATES` exist only inside the list, and the slice assignment at the end erases all of them. Measured, `library.get()` returns `None` for every one of the following templates:

```
ingest_frozen_window_set, join_channel_annotation_table,
evaluate_processed_hb_window_qc, aggregate_window_modality_availability,
extract_processed_hb_channel_window_features, freeze_processed_hb_feature_artifacts,
write_processed_hb_ml_derivatives, nested_grouped_regression,
validate_information_boundary, run_continuous_vas_models
```

The UI cannot select/create these v1.3.0 atoms; a flow that references these `template_id`s gets `None` in `create_atom`. Although the execution layer registers the handlers manually, there is no template or port contract.

```python
# node_templates.py:2312-2322 / 2324-2327
ALL_NODE_TEMPLATES.extend([..., *PROCESSED_HB_V130_TEMPLATES])
...
ALL_NODE_TEMPLATES[:] = discover_method_atom_templates(globals())
ALL_NODE_TEMPLATES.extend(ACQUISITION_TEMPLATES)
```

**Minimal fix**: after the rebuild, append `ALL_NODE_TEMPLATES.extend(PROCESSED_HB_V130_TEMPLATES)` and validate the IDs; or promote the 10 objects to module-level variables. Add a test asserting that "the `template_id`s in all declared containers can be resolved from the library".

---

## 2. [High] Scenario validation compares atom_type against the template ID vocabulary, so a correct flow always produces 7 high false positives

**Location**: `fnirs_flow/registry/validators.py:37-40`

**Trigger**: calling `validate_scenario_constraints(flow, "task")`, including the public `validate_flow(..., scenario_id=...)` path.

**Impact**: the scenario `required` fields are populated with template IDs (`dataset_discovery`, `study_design`, `event_extraction`, `filtering`, `beer_lambert_law`, `design_matrix`, `contrast`, etc.), yet only `atom.atom_type` is collected here. After building a complete task flow with `create_atom`, measurement still returns 7 `high`:

```
dataset_discovery, study_design, event_extraction, filtering,
beer_lambert_law, design_matrix, contrast
```

Conversely, the `ml_model` template has atom_type `ml_classification`, so it can never satisfy the machine_learning scenario requirement. The docstring claims "fallback to legacy node type", but there is no fallback anywhere in the code.

```python
# validators.py:37-40
atom_types = {atom.atom_type for atom in flow.flow_atoms}
required_types = scenario.required_atom_types or scenario.required_node_types
for required_type in required_types:
    if required_type not in atom_types:
```

The test `tests/test_scenarios.py:76-84` constructs a flow manually with `FlowNode(atom_type=<template_id>)`, which happens to bypass the real atom_type and masks this problem.

**Minimal fix**: match against the union of both sets `{atom.atom_type, atom.template_id}`, or change the required semantics to atom_type/operation and build a template-ID→atom_type mapping; add an integration test that generates the flow with `create_atom`.

---

## 3. [High] Data-leakage validation for built-in ML atoms never triggers and misses random/trial_wise

**Location**: `fnirs_flow/registry/validators.py:160-168` (related `node_templates.py:31`, `:1381`)

**Trigger**: creating an ML atom through templates such as `ML_MODEL`/`SVM_MODEL` and setting `config["split_strategy"]="random_trial_split"`, or selecting `random`/`trial_wise` from the template options in the UI.

**Impact**: `if atom.atom_type == "ml_model"` is always false for real templates, because `ML_MODEL.atom_type == "ml_classification"`. Measured:

- A real `ml_model` template atom with `split_strategy="random_trial_split"` → no `ml-leakage-risk`;
- A hand-built `FlowNode(atom_type="ml_model")` → fatal `ml-leakage-risk` appears.

In addition, the `prohibited` set contains only `random_trial_split`/`random_window_split` and their short forms, while `COMMON_PARAMETER_OPTIONS["split_strategy"]` allows `random` and `trial_wise`; these two leakage-risk values can never be flagged.

```python
# validators.py:160-168
if atom.atom_type == "ml_model":
    split = atom.config.get("split_strategy", "")
    prohibited = scenario.constraints.get("prohibited", [])
    prohibited_expanded = set(prohibited)
    for p in prohibited:
        if p.endswith("_split"):
            prohibited_expanded.add(p[:-6])
```

**Minimal fix**: identify ML models by `template_id == "ml_model"` (or operation/category); add `random` and `trial_wise` to prohibited; have tests use `create_atom` instead of a hand-written atom_type.

---

## 4. [High] Syntax errors in local .py files / non-mapping metadata crash registry refresh and API startup outright

**Location**: `fnirs_flow/registry/local_atoms.py:59` (`ast.parse`), `:116` (`metadata` coercion), `:134` (caught tuple)

**Trigger**: any `.py` under `~/.fnirsflow/atoms` (or `FNIRS_LOCAL_ATOM_DIR`) has a syntax error; or a JSON `"metadata"` is a non-mapping such as an integer.

**Impact**: `ast.parse` raises `SyntaxError` and `dict(record.get("metadata") or {})` raises `TypeError`; neither is covered by `except (OSError, ValueError, json.JSONDecodeError)`. The exception bubbles up to `refresh_method_atom_templates`; the lifespan startup of `fnirs_flow/api/app.py` calls it, so a single corrupted user local file prevents the API from starting. Measured:

- `bad.py` with contents `METHOD_ATOM = {this is not python` → `SyntaxError`;
- `{"template_id":"x",...,"metadata":5}` → `TypeError: 'int' object is not iterable`.

```python
# local_atoms.py:59
tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
# :134
except (OSError, ValueError, json.JSONDecodeError) as exc:
# :116
metadata = dict(record.get("metadata") or {})
```

**Minimal fix**: catch `SyntaxError`/`TypeError` (or `Exception`) per file and record it to `errors` with the path; validate `metadata` with `isinstance(..., dict)` first.

---

## 5. [Medium-High] One failing local file discards every valid local atom and leaves the stale cache in the registry

**Location**: `fnirs_flow/registry/atom_templates.py:101-104`, `:124-125`

**Trigger**: any file in the local directory fails JSON/Pydantic validation; especially when local atoms were loaded successfully before and the user replaces one of the files with a bad one.

**Impact**: `if local_discovery.errors:` only sets `local_errors`, and the entire `else` branch (including `LOCAL_METHOD_ATOM_TEMPLATES[:] = local_templates` and `_LOCAL_LIBRARY_STATE = local_state`) is skipped. `raw_combined` then still uses the old `LOCAL_METHOD_ATOM_TEMPLATES`:

- First start: atoms from the valid files in the same directory are ignored as well (measured good.json + bad.json → `local_templates=0`);
- Existing old state: a deleted/corrupted local atom keeps appearing in `ALL_METHOD_ATOM_TEMPLATES`, the API listing, and execution (measured good first, then bad → `local_demo` still in ALL).

```python
# atom_templates.py:101-104 / 124-125
if local_discovery.errors:
    local_errors = local_discovery.errors
else:
    ...
    LOCAL_METHOD_ATOM_TEMPLATES[:] = local_templates
    _LOCAL_LIBRARY_STATE = local_state
```

**Minimal fix**: always update `LOCAL_METHOD_ATOM_TEMPLATES` and `_LOCAL_LIBRARY_STATE` with the templates successfully parsed in this pass, accumulate errors separately and return them, and purge stale IDs.

---

## 6. [Medium] Local atoms are silently merged into the built-in template with the same operation and "disappear"

**Location**: `fnirs_flow/registry/atom_templates.py:43-73` (call sites `:126-131`)

**Trigger**: a local template has the same `category`, the same `operation`, the same ports, and the same `default_config` as a built-in template, e.g., when the user copies/wraps TDDR.

**Impact**: `_merge_compatible_operation_templates` does not distinguish `origin` and folds the local template into the canonical one as an "evidence variant"; `merged_template_ids` is only a return value with no alias resolution, so the local `template_id` disappears from `ALL_METHOD_ATOM_TEMPLATES`. Measured, with a local `my_tddr` (operation=`tddr`, ports/default identical to `tddr_motion_correction`) after refresh:

```
merged_template_ids = {'my_tddr': 'tddr_motion_correction'}
library.get('my_tddr') is None
```

The local implementation, provenance, and readiness never take effect; a flow referencing that ID gets `None` on creation.

```python
# atom_templates.py:43-50 / 59-64
template = source.model_copy(deep=True)
operation = str(template.operation or template.atom_type)
...
if ([port.model_dump(...) ...] != [...] or canonical.default_config != template.default_config):
    consolidated.append(template)
```

**Minimal fix**: merge only when `origin == MethodAtomOrigin.EVIDENCE_DERIVED`; never merge local `IMPORTED`/`USER_CREATED`, or keep the local ID as an alias and let `create_atom`/`get` resolve it.

---

## 7. [Medium] Missing packaged CSVs silently return an empty library/empty evidence, and the whole literature feature disappears

**Location**: `fnirs_flow/registry/methodatom_library.py:196-198`, `:81-82`

**Trigger**: `method_atoms.csv` or `atom_evidence_links.csv` is missing or renamed in packaging/installation/custom paths.

**Impact**: `load_literature_method_atom_templates` directly `return []`s for a non-existent CSV; `_load_evidence_link_refs` directly `return {}`s for non-existent links; there is no logging or exception. `ensure_literature_method_atom_templates_current(force=True)` at module import still succeeds, with `loaded_templates=0` in the state, but the API/UI only sees an empty list. If only the links are missing, the `evidence_refs` of all literature templates become empty (compounded by the fallback defect in #8), and all 3222 evidence links are lost.

```python
# methodatom_library.py:196-198
path = Path(csv_path)
if not path.exists():
    return []
# methodatom_library.py:81-82
if not path.exists():
    return {}
```

**Minimal fix**: `raise FileNotFoundError` when a default in-package path is missing, or at least record an error in the state and validate the loaded count; only allow user-explicitly-supplied optional paths to be missing.

---

## 8. [Medium-Low] The evidence_refs fallback is unreachable, and link references are not deduplicated

**Location**: `fnirs_flow/registry/methodatom_library.py:71-76`, `:85-90`

**Trigger**: the CSV `evidence_refs` is not a valid JSON array (currently all 114/114 rows are plain text, such as `synthesis_of_extracted_literature`, `Cohen1988`, `Homer3_hmrR_GLM` — not a single row is a JSON array), or the same atom's `evidence_ref` is duplicated in links (there are currently 7 duplicate pairs).

**Impact**: `_safe_json(value, [])` already returns `[]` (a list) when parsing fails, so the following `if isinstance(refs, list): return [...]` returns an empty list immediately, and the fallback on lines 75-76 that "treats the raw text as one ref" is never reachable. Therefore:

- when links are missing/incomplete, the new atom's `evidence_refs` are silently empty;
- when links exist, `setdefault(...).append(...)` does not deduplicate; `ATOM_data_import` measured 224 refs with only 221 unique, `ATOM_methods_report` 43→36, so evidence counts/audit are inflated.

```python
# methodatom_library.py:72-76
refs = _safe_json(row.get("evidence_refs", ""), [])
if isinstance(refs, list):
    return [str(ref) for ref in refs]
ref = row.get("evidence_refs", "").strip()
return [ref] if ref else []
# :90
refs_by_atom.setdefault(target_id, []).append(evidence_ref)
```

**Minimal fix**: use `_safe_json(value, None)` to distinguish "parse failure" from "empty list" and fall back to the raw text on failure; deduplicate link writes with `dict.fromkeys`; optionally also filter by `target_object_type == "method_atom"`.
