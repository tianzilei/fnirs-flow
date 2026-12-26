"""Load literature-derived MethodAtom templates bundled with the package."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from fnirs_flow.flow import research_parameters
from fnirs_flow.flow.atoms import AtomPort, BackendBinding, MethodAtomCategory, MethodAtomOrigin
from fnirs_flow.flow.data_export_contract import EXPORT_TYPES
from fnirs_flow.flow.operation_parameters import REQUIRED_ATOM_PARAMETERS
from fnirs_flow.infrastructure.evidence_review import review_issue
from fnirs_flow.registry.node_library import MethodAtomTemplate

PACKAGE_LIBRARY_DIR = Path(__file__).resolve().parent / "methodatom_lib"
METHOD_ATOMS_CSV = PACKAGE_LIBRARY_DIR / "method_atoms.csv"
ATOM_EVIDENCE_LINKS_CSV = PACKAGE_LIBRARY_DIR / "atom_evidence_links.csv"
RUNTIME_TEMPLATE_STATE_JSON = PACKAGE_LIBRARY_DIR / "runtime_template_state.json"

DOMAIN_CATEGORY_MAP: dict[str, MethodAtomCategory] = {
    "data_import": MethodAtomCategory.DATA,
    "acquisition": MethodAtomCategory.DATA,
    "preprocessing": MethodAtomCategory.PREPROCESSING,
    "physiology": MethodAtomCategory.PREPROCESSING,
    "qc": MethodAtomCategory.VALIDATION,
    "analysis": MethodAtomCategory.ANALYSIS,
    "machine_learning": MethodAtomCategory.ANALYSIS,
    "deep_learning": MethodAtomCategory.ANALYSIS,
    "reporting": MethodAtomCategory.VALIDATION,
    "export": MethodAtomCategory.EXPORT,
}

_LOADED = False
_LOADED_LIBRARY_STATE: dict[str, Any] | None = None
LITERATURE_METHOD_ATOM_TEMPLATES: list[MethodAtomTemplate] = []


def _safe_json(value: str, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


def _schema_type(value: str, fallback: str) -> str:
    parsed = _safe_json(value, {})
    if isinstance(parsed, dict):
        schema_type = parsed.get("type")
        if schema_type:
            return str(schema_type)
    return fallback


def _template_id(atom_id: str) -> str:
    normalized = atom_id.strip().lower()
    if normalized.startswith("atom_"):
        normalized = normalized[5:]
    return f"atom_{normalized}"


def _method_name(row: dict[str, str]) -> str:
    label = row.get("method_label", "").strip()
    if label:
        return label
    operation = row.get("operation", "").replace("_", " ").strip()
    return operation.title() if operation else row["atom_id"]


def _evidence_refs(row: dict[str, str]) -> list[str]:
    refs = _safe_json(row.get("evidence_refs", ""), None)
    if isinstance(refs, list):
        return [str(ref) for ref in refs]
    ref = (refs if isinstance(refs, str) else row.get("evidence_refs", "")).strip()
    return [item.strip() for item in ref.split("|") if item.strip()]


def _load_evidence_link_refs(csv_path: str | Path) -> tuple[dict, dict, dict]:
    """Keep withheld links auditable without citing them in a Flow or a report."""
    path = Path(csv_path)
    confirmed: dict[str, list[str]] = {}
    background: dict[str, list[str]] = {}
    excluded: dict[str, list[str]] = {}
    if not path.exists():
        return confirmed, background, excluded
    sources = {}
    source_path = path.with_name("sources.csv")
    if source_path.is_file():
        with source_path.open(newline="", encoding="utf-8-sig") as handle:
            sources = {row["source_id"]: row for row in csv.DictReader(handle)}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            kind = row.get("target_object_type", "").strip()
            target = row.get("target_object_id", "").strip()
            ref = row.get("evidence_ref", "").strip()
            if not target or not ref or kind not in {"method_atom", "background_only"}:
                continue
            if kind == "background_only":
                bucket = background
            elif review_issue(row, sources.get(row.get("source_id", ""))):
                bucket = excluded
            else:
                bucket = confirmed
            values = bucket.setdefault(target, [])
            if ref not in values:
                values.append(ref)
    return confirmed, background, excluded


def _count_csv_rows(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open(newline="", encoding="utf-8") as f:
        return sum(1 for _ in csv.DictReader(f))


def method_atom_library_state(
    method_atoms_path: str | Path = METHOD_ATOMS_CSV,
    evidence_links_path: str | Path = ATOM_EVIDENCE_LINKS_CSV,
) -> dict[str, Any]:
    """Return simple path, row-count, size, and timestamp metadata."""
    atoms_path = Path(method_atoms_path)
    links_path = Path(evidence_links_path)
    sources_path = links_path.with_name("sources.csv")
    return {
        "method_atoms_csv": str(atoms_path),
        "sources_modified": sources_path.stat().st_mtime_ns if sources_path.exists() else 0,
        "atom_evidence_links_csv": str(links_path),
        "method_atoms_rows": _count_csv_rows(atoms_path),
        "atom_evidence_links_rows": _count_csv_rows(links_path),
        "method_atoms_size": atoms_path.stat().st_size if atoms_path.exists() else 0,
        "atom_evidence_links_size": links_path.stat().st_size if links_path.exists() else 0,
        "method_atoms_modified": atoms_path.stat().st_mtime_ns if atoms_path.exists() else 0,
        "atom_evidence_links_modified": links_path.stat().st_mtime_ns if links_path.exists() else 0,
    }


def write_runtime_state(state: dict[str, Any], cache_dir: str | Path) -> Path:
    """Persist registry state atomically outside immutable package resources."""
    directory = Path(cache_dir)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "runtime_template_state.json"
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temporary.replace(target)
    return target


@lru_cache(maxsize=1)
def _cedalion_enrichment() -> tuple[Any, Any]:
    """Load optional Cedalion enrichment lazily, never during metadata import."""
    try:
        from fnirs_flow.adapters.cedalion_bindings import get_cedalion_binding, is_verified_cedalion_atom
    except ImportError:
        return (lambda _atom_id: None, lambda _atom_id: False)
    return get_cedalion_binding, is_verified_cedalion_atom


def _ports(row: dict[str, str]) -> list[AtomPort]:
    if row.get("atom_id") == "ATOM_block_average":
        return [
            AtomPort(name="haemoglobin", direction="in", schema="HaemoglobinData"),
            AtomPort(name="events", direction="in", schema="EventData"),
            AtomPort(name="output_data", direction="out", schema="AveragedResponse"),
        ]
    input_record = _safe_json(row.get("input_schema", ""), {})
    output_record = _safe_json(row.get("output_schema", ""), {})
    if isinstance(input_record, dict) and isinstance(output_record, dict):
        if isinstance(input_record.get("ports"), list) and isinstance(output_record.get("ports"), list):
            return [
                AtomPort.model_validate({**port, "direction": direction})
                for direction, record in (("in", input_record), ("out", output_record))
                for port in record["ports"]
            ]
    input_schema = _schema_type(row.get("input_schema", ""), "Any")
    if row.get("atom_id") == "ATOM_channel_distance_computation":
        input_schema = "RawData"
    if row.get("atom_id") == "ATOM_hardware_import":
        input_schema = "FilePath"
    output_schema = _schema_type(row.get("output_schema", ""), "Any")
    input_name = row.get("input_port", "").strip() or row.get("required_input", "").strip() or "input"
    output_name = row.get("output_port", "").strip() or row.get("produced_output", "").strip() or "output"
    return [
        AtomPort(name=input_name, direction="in", schema=input_schema),
        AtomPort(name=output_name, direction="out", schema=output_schema),
    ]


def _default_config(row: dict[str, str]) -> dict[str, Any]:
    parameters = _safe_json(row.get("parameters", ""), {})
    if not isinstance(parameters, dict):
        parameters = {"value": parameters}
    parameter_status = _safe_json(row.get("parameter_status", ""), {})
    if not isinstance(parameter_status, dict):
        parameter_status = {}

    # Literature values are candidates unless the library explicitly records
    # a reviewed project default.  Passing reported/inferred values directly
    # to an adapter turns evidence into an accidental executable policy.
    executable_defaults = {
        key: value
        for key, value in parameters.items()
        if parameter_status.get(key) == "project_default"
    }
    execution_readiness = (
        row.get("execution_readiness", "").strip()
        or row.get("readiness_status", "").strip()
        or "needs_attention"
    )
    return {
        **executable_defaults,
        "source_atom_id": row.get("atom_id", ""),
        "source_study_id": row.get("study_id", ""),
        "target_flow_slot": row.get("target_flow_slot", ""),
        "scenario": row.get("scenario", ""),
        "readiness_status": execution_readiness,
        "execution_readiness": execution_readiness,
        "execution_scope": row.get("execution_scope", "").strip() or "run",
        "missing_for_execution": row.get("missing_for_execution", "").strip(),
        "confidence": row.get("confidence", ""),
        "review_required": row.get("review_required", ""),
        "parameter_candidates": parameters,
        "parameter_status": parameter_status,
    }


def load_literature_method_atom_templates(
    csv_path: str | Path = METHOD_ATOMS_CSV,
    evidence_links_path: str | Path = ATOM_EVIDENCE_LINKS_CSV,
) -> list[MethodAtomTemplate]:
    """Load synthesized MethodAtom records as built-in template definitions."""
    path = Path(csv_path)
    if not path.exists():
        return []

    evidence_refs_by_atom, background_refs, excluded_refs = _load_evidence_link_refs(evidence_links_path)
    templates: list[MethodAtomTemplate] = []
    seen_ids: set[str] = set()
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            atom_id = row.get("atom_id", "").strip()
            if not atom_id:
                raise ValueError(f"Invalid MethodAtom resource {path}: atom_id is required")
            template_id = _template_id(atom_id)
            if template_id in seen_ids:
                raise ValueError(f"Duplicate MethodAtom template id in {path}: {template_id}")
            seen_ids.add(template_id)
            domain = row.get("domain", "").strip()
            category = DOMAIN_CATEGORY_MAP.get(domain, MethodAtomCategory.ANALYSIS)
            operation = row.get("operation", "").strip() or None
            target_atom_type = row.get("target_atom_type", "").strip()
            atom_type = target_atom_type or operation or atom_id.lower()
            get_cedalion_binding, is_verified_cedalion_atom = _cedalion_enrichment()
            backend_operation = get_cedalion_binding(atom_id)
            default_config = _default_config(row)
            description = row.get("notes", "").strip()
            if atom_id == "ATOM_hardware_import":
                default_config["hardware_format"] = "snirf"
                description = "Import a device export in standard SNIRF format."
            required_params = REQUIRED_ATOM_PARAMETERS.get(operation or "", ())
            for name in required_params:
                default_config.setdefault(name, None)
            verified_backend_binding = bool(
                backend_operation and is_verified_cedalion_atom(atom_id)
            )
            if backend_operation and not verified_backend_binding:
                default_config["readiness_status"] = "needs_attention"
                default_config["verification_status"] = "contract_test_required"
            elif not backend_operation:
                default_config["readiness_status"] = "needs_attention"
            evidence_conditions = {
                key: _safe_json(row.get(key, "").strip(), row.get(key, "").strip())
                for key in (
                    "applicable_when", "not_applicable_when", "required_metadata_keys",
                    "required_user_confirmations", "evidence_use", "method_readiness",
                )
            }
            tags = [
                "literature_derived",
                "methodatom_library",
                domain,
                row.get("scenario", "").strip(),
            ]
            if backend_operation:
                tags.append("cedalion")
                if not is_verified_cedalion_atom(atom_id):
                    tags.append("experimental")
            options = {}
            specs: dict[str, dict[str, Any]] = {}
            if row.get("target_flow_slot") in research_parameters.SLOTS:
                keys = default_config["parameter_candidates"].keys()
                specs = research_parameters.parameter_specs(keys)
                options = {name: values for name, values in research_parameters.CHOICES.items() if name in keys}
                default_config.update(dict.fromkeys(keys))
                tags.append("research")
                if operation in {"montage_harmonization", "mtrenirs_embedding", "causal_morph", "direct_lingam"}:
                    tags.append("experimental")
            if operation == "stratified_channel_qc_audit":
                default_config["missing_for_execution"] = "Connect ChannelQC and ProbeGeometry and specify thresholds."
                specs.update({
                    "short_channel_max_mm": {"type": "number", "control": "number",
                                             "description": "Short channels are at or below this distance in mm."},
                    "sci_threshold": {"type": "number", "control": "number", "minimum": 0, "maximum": 1,
                                      "description": "Minimum SCI required at every wavelength."},
                })
            if operation == "graph_theory_metrics":
                default_config.setdefault("threshold", 0.0)
                specs["threshold"] = {"type": "number", "control": "number", "minimum": 0,
                                      "description": "Threshold absolute weights. Normalize by max |weight|."}
            if operation in {"dcm_fnirs", "sensitivity_analysis"}:
                default_config["spatial_priors"] = None
                specs.update(research_parameters.parameter_specs(["spatial_priors"]))
            if operation == "dcm_fnirs":
                options["method"] = ["spm_prepared_fisher", "spm_deterministic"]
                extra = ("nirs_paths", "green_function_path", "position_path")
                default_config.update(dict.fromkeys(extra))
                specs.update(research_parameters.parameter_specs((*extra, "dcm_model_path", "spm_path")))
                specs["method"] = {"type": "text", "control": "select", "description":
                    "Use spm_deterministic with spatial_priors or spm_prepared_fisher without priors."}
            if operation == "sensitivity_analysis":
                options["method"] = ["spm_precomputed_mmc"]
                specs["method"] = {"type": "text", "control": "select"}
            composite_registration = operation == "nirs_spm_spatial_registration_projection"
            templates.append(
                MethodAtomTemplate(
                    template_id=template_id,
                    name=_method_name(row),
                    category=category,
                    atom_type=atom_type,
                    operation=operation,
                    description=description,
                    default_config=default_config,
                    parameter_options={"artifact_type": list(EXPORT_TYPES)} if operation == "data_export" else options,
                    parameter_specs={
                        **{name: {"type": "number", "control": "number"} for name in required_params},
                        **specs,
                        **{
                            name: {"type": "text", "control": "path"}
                            for name in ("dcm_model_path", "position_path", "green_function_path")
                            if operation == "sensitivity_analysis"
                        },
                    },
                    metadata={
                        "evidence_conditions": {key: value for key, value in evidence_conditions.items() if value},
                        **({"excluded_evidence_refs": excluded_refs[atom_id]} if atom_id in excluded_refs else {}),
                        **({"background_refs": background_refs[atom_id]} if atom_id in background_refs else {}),
                    },
                    ports=_ports(row),
                    origin=MethodAtomOrigin.EVIDENCE_DERIVED,
                    evidence_refs=evidence_refs_by_atom.get(
                        atom_id, [] if atom_id in background_refs or atom_id in excluded_refs else _evidence_refs(row)
                    ),
                    reference=(
                        "; ".join(evidence_refs_by_atom.get(atom_id, []))
                        if atom_id in excluded_refs else row.get("evidence_refs", "").strip()
                    ),
                    implementation_module=(
                        "fnirs_flow.execution.acquisition_handlers" if composite_registration else None
                    ),
                    implementation_callable=operation if composite_registration else None,
                    tags=[tag for tag in tags if tag],
                    backend_binding=(
                        BackendBinding(
                            backend_id="cedalion",
                            operation=backend_operation,
                            version_spec=">=26.5,<27",
                        )
                        if backend_operation
                        else None
                    ),
                )
            )
    return templates


def ensure_literature_method_atom_templates_current(
    *,
    force: bool = False,
    write_state: bool = True,
) -> dict[str, Any]:
    """Reload bundled literature templates when their CSV inputs changed."""
    global _LOADED, _LOADED_LIBRARY_STATE

    library_state = method_atom_library_state()
    changed = force or not _LOADED or library_state != _LOADED_LIBRARY_STATE
    if changed:
        loaded = load_literature_method_atom_templates()
        LITERATURE_METHOD_ATOM_TEMPLATES[:] = loaded
        _LOADED = True
        _LOADED_LIBRARY_STATE = library_state

    state = {
        **library_state,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "changed": changed,
        "loaded_templates": len(LITERATURE_METHOD_ATOM_TEMPLATES),
    }
    # ``write_state`` is retained for API compatibility. Package resources are
    # immutable; composition roots persist this state to their configured cache.
    return state


ensure_literature_method_atom_templates_current(force=True, write_state=False)
