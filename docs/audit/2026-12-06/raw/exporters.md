# fnirs-flow v1.3.0 exporters read-only audit

Audit scope: all 11 `.py` files under `fnirs_flow/exporters/` (package_exporter / package_importer / package_policy / package_verifier / inclusion_audit / methods_report / reports / reportlets / reproducibility / outputs / `__init__`). The repository was read-only, and no git operations were performed; all verification scripts and temporary artifacts exist only under `.tmp/audit/`.

Verification method: Python 3.10.22, `PYTHONDONTWRITEBYTECODE=1 HOME=$PWD/.tmp/home`, calling the exporter API directly to construct small zip/import directories; pytest was not run and no network was used. Each of the following 10 findings has at least one piece of measured evidence (summary at the end of the document).

---

## 1. [High] zip member path aliases / case / Unicode normalization can overwrite already hash-verified files

**Location**: `fnirs_flow/exporters/package_importer.py:185-190`, `fnirs_flow/exporters/package_importer.py:266-269`; `fnirs_flow/exporters/package_policy.py:64`; `fnirs_flow/exporters/package_verifier.py:145-147`

**Trigger**: the archive contains both `plan.json` (present in `manifest.files` with a correct hash) and `./plan.json` (undeclared, with malicious JSON content), or `PLAN.json` / NFC/NFD variants.

**Impact**: `_validate_zip_path` first does `PurePosixPath(member.rstrip("/"))`, so `"./plan.json"` is normalized and passes the check; `_extract_validated_members`, however, writes to disk using the raw `info.filename`, so `./plan.json` overwrites `plan.json`. `validate_archive_size` only compares raw strings (`package_policy.py:64`) and does not consider the two to be duplicates. In the measured run `verify_package` returned `valid=True` (with only a single `Unexpected files: {'./plan.json'}` warning), and after `import_package` succeeded the `plan.json` on disk held the undeclared malicious content, making checksum verification meaningless. Case/Unicode variants behave the same way on macOS default case-insensitive APFS.

```python
path = PurePosixPath(member.rstrip("/"))
...
target = (outdir / member).resolve()
return target.is_relative_to(outdir.resolve())
```

```python
target = (extract_dir / info.filename).resolve()
target.parent.mkdir(parents=True, exist_ok=True)
with zf.open(info) as source, target.open("wb") as destination:
```

**Minimal fix**: before `PurePosixPath`, reject empty segments, `.`, and `..` based on the raw `member.split("/")`; use the normalized path as the sole key for duplicate detection (including `casefold()` and `unicodedata.normalize("NFC", ...)` conflicts); after writing to disk, recompute the hashes of the files on disk from the manifest instead of only hashing the zip members.

---

## 2. [High] the manifest's self-declared size_policy can raise the default 10 MiB limit to 8 GiB, reading whole files into memory / writing them to disk on package import

**Location**: `fnirs_flow/exporters/package_policy.py:76-93`; `fnirs_flow/exporters/package_importer.py:255`; `fnirs_flow/infrastructure/portability.py:171`

**Trigger**: a malicious package writes `size_policy: {max_package_bytes/max_uncompressed_bytes/max_member_bytes: 8 GiB}` into `manifest.json`, while the actual archive is under 10 MiB and contains one roughly 7.5 GiB `.txt` (with the compression ratio tuned below 1000) or a non-text member of the same size.

**Impact**: `validate_archive_size` enforces an 8 GiB absolute cap first, then fully trusts the policy declared inside the package (the `defaults` are overridden by the in-package values). In the import validation stage, `find_archive_absolute_path_records(zf)` performs a full `zf.read(info)` on every text member; the 7.5 GiB of bytes is then decoded into a str, which usually OOMs outright; if the member does not have a text extension, `_extract_validated_members` writes about 7.5 GiB to disk. In the measured run, a 12 MiB `.txt` plus a self-declared 32 MiB policy bypassed the default 10 MiB and imported successfully (`big.txt` 12,582,912 bytes), proving that the limit is controlled by the attacker.

**Minimal fix**: for "untrusted packages" use a local limit independent of in-package declarations (for example, keep the 10 MiB default and require explicit `--allow-large-package` authorization to exceed it); change `find_archive_absolute_path_records` to scan in chunks/streaming with a total scanned-bytes budget; count bytes written to disk from the actual bytes written rather than from `ZipInfo.file_size`.

---

## 3. [High] the quarantine audit is derived only from plan.json, so imported_custom atoms unique to the DAG/flow are not quarantined

**Location**: `fnirs_flow/exporters/package_importer.py:340-359`, `fnirs_flow/exporters/package_importer.py:369-375`

**Trigger**: `execution_dag.json` (or `flow.json`) contains an atom with `origin: "imported"` / `execution_trust_level: "imported_custom"`, but that atom is absent from `plan.json`, or the plan has a different id.

**Impact**: `_plan_atom_records(plan)` iterates only the plan's four arrays `method_atoms/preprocessing_atoms/analysis_atoms/output_atoms`; the DAG loop only tags atoms already in `quarantined_ids` and never re-determines origin/trust. As a result, the custom atom in the DAG keeps `security_status: "trusted"` and `import_metadata["quarantined_atoms"]` is empty; `assert_atom_security()` only checks `quarantined/blocked` and lets it through directly, and the quarantine pre-check of `rerun_package` does not see it either. In the measured run, after constructing such a package, `quarantined=[]` and `assert_atom_security` PASSED.

```python
for atom in _plan_atom_records(plan):
    ...
    is_custom = trust_level in {"project_custom", "imported_custom"} or origin in {"imported", "user_created"}
    if is_custom:
        atom["security_status"] = "quarantined"
        atom_id = atom.get("atom_id", operation)
```

```python
for atom in dag.get("atoms", dag.get("nodes", [])):
    if str(atom.get("atom_id") or atom.get("step_id")) in quarantined_ids:
        atom["security_status"] = "quarantined"
```

**Minimal fix**: run the same trust/origin/registry determination over all atoms in `plan.json`, `flow.json`, `execution_dag.json`, and `method_atom_manifest.json`, merge the quarantine set, and then write it back uniformly; atoms in the DAG that are unknown or have origin=custom should be quarantined by default.

---

## 4. [High] subject labels in an untrusted data_manifest are unvalidated, so the output directory can escape on rerun

**Location**: `fnirs_flow/exporters/package_importer.py:103-114` (the trigger point is in `rerun_package`, `package_importer.py:602-617`); the actual downstream concatenation is at `fnirs_flow/execution/orchestrator_impl.py:573`

**Trigger**: the imported package's `data_manifest.json` sets `subject_session_runs[].subject` (or session/task/run) to `"../../../Library/LaunchAgents"`.

**Impact**: `_relink_manifest` calls `create_external_data_uri` on `relative_path`; the path itself is validated, but the `subject/session/task/run` labels are preserved verbatim. `resolve_runs` in `ExecutionService` uses these values to call `_build_run_id`, producing `sub-../../../Library/LaunchAgents_ses-...`, and then executes `run_outdir = outdir / run_ctx.run_id; run_outdir.mkdir(parents=True, exist_ok=True)`; `Path.resolve()` shows that this directory escapes `outdir`. In the measured run with `subject="../../../Library/LaunchAgents"`, the run output directory resolved outside outputs, and subsequent reports/artifacts were written to an external directory. The trigger requires the user to run rerun/execute on the imported package, but that is exactly the package import workflow.

**Minimal fix**: in `import_package`/`_relink_manifest`, reuse the BIDS label validation for `subject/session/task/run` (only `[A-Za-z0-9_-]+`, same as `reports._sanitize_bids_label`) and reject the import when invalid; on the execution side, validate/encode `run_id` again as defense in depth.

---

## 5. [High] import is non-transactional with no integrity gate: an empty package also counts as success, and failures/overwrites leave mixed or half-finished state

**Location**: `fnirs_flow/exporters/package_importer.py:296-305`, `316-322`, `385-397`

**Trigger**:
- an empty zip, or a package containing only `derivatives/`;
- the top level of `plan.json` is a valid JSON array (not an object), or a subsequent quarantine/relink throws an exception;
- importing into a project directory that already has `compiled/` (which is exactly what the API's `project_layout=True` does, see `fnirs_flow/api/routers/packages.py:124`);
- `data_root` is missing files.

**Impact**:
- an empty zip returns `extracted_files=[]` and writes `import_metadata.json` (`read_only=True`), and the CLI prints success;
- extraction writes directly to the final `outdir`, with no temporary directory / rollback / `finally`; in the measured run, when plan was `[]`, after the exception the directory retained `plan.json` and `execution_dag.json` but had no `import_metadata.json`;
- old files in the existing target directory that are not part of the new package are not cleared, so the old `compiled` is mixed with the new package; the API throws 500 before `store.update_flow()`, but the project state has already been modified;
- the `missing_paths` returned by `_relink_manifest` are discarded, so `relinked=True` is still set when all data files are missing (in the measured run, an empty `data_root` directory also returned success), and the problem is only exposed later during rerun.

```python
outdir.mkdir(parents=True, exist_ok=True)
extract_dir = outdir / "compiled" if project_layout else outdir
extract_dir.mkdir(parents=True, exist_ok=True)
...
extracted_files = _extract_validated_members(zf, file_infos, extract_dir)
```

```python
if relink_data and data_root is not None:
    if manifest_path.exists():
        _relink_manifest(manifest, Path(data_root))
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        ...
        relinked = True
```

**Minimal fix**: first extract to a temporary directory at the same level as `outdir`, complete required-file validation for plan/dag, quarantine, and relink, then atomically replace; clean up in `finally` on exception; reject a non-empty target or explicitly clear `compiled`; include `missing_paths` in the return value and fail when it is non-empty (or at least set `relinked=False` and emit a warning).

---

## 6. [Medium-High] verifier judges PASS for files "declared as required by the manifest but absent from the archive"

**Location**: `fnirs_flow/exporters/package_verifier.py:122-140`

**Trigger**: the `files` of `manifest.json` contains `plan.json`, `execution_dag.json`, `adapter_manifest.json`, `risk_register.json`, `reproducibility_manifest.json`, but the zip contains only `manifest.json`; the hash fields are filled with arbitrary values.

**Impact**: the required-file check only tests `req_file not in manifest_files` and never checks `zf.namelist()`; in the subsequent verification loop, when `file_path not in zf.namelist()` and the file belongs to the required branch, it does `pass` (the comment says "Already reported as missing", but nothing was actually reported). In the measured run, when all 5 required files were missing and the hashes were `deadbeef`, `verify_package` returned `valid=True, missing_files=[], checksum_mismatches=[], errors=[]`. Users/CI would consider the package complete.

```python
for req_file in required_files:
    result.checked_files.append(req_file)
    if req_file not in manifest_files:
        result.missing_files.append(req_file)
...
else:
    if file_path in required_files:
        # Already reported as missing
        pass
```

**Minimal fix**: required files must also exist in `zf.namelist()`; when missing, add them to `missing_files` and/or `errors` and set `valid=False`; do not use an empty `pass` branch.

---

## 7. [Medium] the exporter can produce a package that its own verifier/importer necessarily rejects (>5000 members, compression ratio >1000)

**Location**: `fnirs_flow/exporters/package_exporter.py:635-645`; the limit constants/validation are in `fnirs_flow/exporters/package_policy.py:14`, `package_policy.py:62-74`

**Trigger**: `outdir/derivatives` contains 5001 tiny files; or a 2 MiB highly compressible `.txt` exists (such as an all-zero matrix).

**Impact**: `export_package` only checks package size, total uncompressed size, and single-member size, and does not check `MAX_PACKAGE_FILES` and `MAX_COMPRESSION_RATIO`. In the measured run, 5001 files of 4 bytes each exported successfully (632,599 bytes), after which `verify_package` reported `Package contains too many files` and `import_package` rejected it as well; a 2 MiB all-zero text exported into a 2,943-byte package, and verify reported `compression ratio is too high`. That is, the export succeeds but the package cannot be verified/imported.

```python
with zipfile.ZipFile(package_path, "r") as zf:
    infos = zf.infolist()
    uncompressed_size = sum(info.file_size for info in infos)
exceeded = ""
if (package_path.stat().st_size > size_policy.max_package_bytes
        or uncompressed_size > size_policy.max_uncompressed_bytes):
```

**Minimal fix**: after writing/closing the zip, call the same `validate_archive_size` as the verifier (including file count and compression ratio), and on failure delete the finished artifact and raise an equivalent error; or pre-count the member count and compression ratio while writing.

---

## 8. [Medium] export is non-atomic: a failure truncates an existing old package and leaves a partial package

**Location**: `fnirs_flow/exporters/package_exporter.py:438`, `package_exporter.py:651`

**Trigger**: `package_path` already holds a good old package; the current export throws `ValueError` in `add_portable_file` because of a machine-local path, non-UTF-8 CSV, invalid JSON, etc., or the disk/zip write is interrupted.

**Impact**: `ZipFile(package_path, "w")` truncates the old package right at the start; the exception path has no `try/finally` to delete the half-finished artifact, and only the "final size exceeds limit" error calls `unlink`. In the measured run, with the target pre-populated as `OLD-GOOD-PACKAGE`, after the export threw an error because a CSV contained `/Users/...`, the target still existed but had become an 858-byte partial package; the user loses both the old package and the new one.

**Minimal fix**: write to a temporary file in the same directory (e.g. `package_path.with_name(package_path.name + ".tmp")`), and after all content + manifest + size validation succeed, call `os.replace(tmp, package_path)`; delete the temporary file in `except BaseException`; do not touch the official path on failure.

---

## 9. [Medium] trust_atom cannot trust atoms that "use the operation as the quarantine id", leaving the package permanently non-rerunnable

**Location**: `fnirs_flow/exporters/package_importer.py:357-359` and `fnirs_flow/exporters/package_importer.py:484`

**Trigger**: an atom in `plan.json` has no `atom_id`, but the operation is a custom operation with `origin=imported` or `execution_trust_level=imported_custom`.

**Impact**: during import `atom_id = atom.get("atom_id", operation)`, so `quarantined_atoms` records the operation name; the `trust_atom` loop only tests `atom.get("atom_id") == atom_id`, cannot find that atom, and returns `{"error": "Atom not found: ..."}`. `rerun_package` then refuses to execute because the metadata still contains a quarantine record; `fork_package(unfork=True)` keeps the quarantine decision per the code comment and cannot clear it, so the user can only edit the JSON by hand. In the measured run it returned `Atom not found`.

```python
atom_id = atom.get("atom_id", operation)
if atom_id not in import_metadata["quarantined_atoms"]:
    import_metadata["quarantined_atoms"].append(atom_id)
```

```python
for atom in _plan_atom_records(plan):
    if atom.get("atom_id") == atom_id:
```

**Minimal fix**: extract a canonical atom id function (`atom_id or operation or template_id`) and use the same function for import, writing to plan/flow/DAG, `trust_atom`, and metadata cleanup; perform a one-time id migration for old packages.

---

## 10. [Medium] Inclusion audit computes the missing count by multiplying back from a float, producing a false "Missing Age for 0/10" report

**Location**: `fnirs_flow/exporters/inclusion_audit.py:154`, `inclusion_audit.py:160`

**Trigger**: 1 of 10 subjects is missing `age` (a required field), and `age` completeness = 0.9.

**Impact**: `int((1.0 - 0.9) * 10)` is actually `int(0.9999999999999998) = 0`, so the risk message becomes `Missing Age for 0/10 subjects` while `subjects_with_missing_fields=1`, and the same report contradicts itself; other values of n also produce off-by-one errors. The field completeness itself is correct; only the numerator of the risk message is wrong.

```python
completeness = result.field_completeness.get(field.field_id, 0.0)
if completeness < 1.0:
    ...
    missing = int((1.0 - completeness) * n)
    ...
    message=f"Missing {field.name} for {missing}/{n} subjects",
```

**Minimal fix**: use an integer count directly, `missing = n - field_counts[field.field_id]`, or accumulate the per-field missing count while iterating subjects; do not back-derive it from the float completeness.

---

## Measured evidence summary

| # | Probe | Result |
|---|---|---|
| 1 | Package contains `plan.json` + `./plan.json`, manifest declares only the former | verify valid=True (warning only); plan after import is malicious content |
| 1 | `plan.json` + `PLAN.json` (APFS case-insensitive) | Also verify PASS; after import it is malicious content |
| 2 | Self-declared 32 MiB policy + 12 MiB `.txt` | Still imports successfully under the default 10 MiB; can be scaled to 8 GiB, with text members fully read by `zf.read` |
| 3 | plan empty, `imported_custom` atom in the DAG | `quarantined=[]`; `assert_atom_security` PASSED |
| 4 | data_manifest `subject="../../../Library/LaunchAgents"` | After `_build_run_id` the output directory resolves outside `outputs` |
| 5 | Empty zip / plan=`[]` / empty data_root | Empty package succeeds and writes metadata; after plan=`[]` residual files have no metadata; missing data still `relinked=True` |
| 6 | All 5 required files missing, hashes `deadbeef` | verify valid=True, missing/errors both empty |
| 7 | 5001 4B files / 2 MiB all-zero `.txt` | Export succeeds; verify/import report too many files / ratio too high respectively |
| 8 | Existing old package + CSV containing an absolute path | Old package truncated to an 858-byte partial package, exception thrown |
| 9 | imported_custom atom without atom_id | `trust_atom` returns `Atom not found` |
| 10 | 10 subjects with 1 age missing | Report `Missing Age for 0/10 subjects` |
