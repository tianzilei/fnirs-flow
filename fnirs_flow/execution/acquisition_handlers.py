"""Backend-independent acquisition operations and explicit typed port routing."""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from fnirs_flow.execution.artifacts import ArtifactRecord, ArtifactStore

OPERATIONS = frozenset(
    {
        "omm_reader",
        "dark_current_correction",
        "intensity_validity_check",
        "select_channels",
        "brainstorm_digitize_import",
        "assign_probe_geometry",
        "nirs_spm_spatial_registration",
        "nirs_spm_spatial_registration_projection",
        "nirs_spm_anatomical_labeling",
        "resolve_pathlength_factors",
        "shimadzu_native_hb",
        "write_snirf",
        "write_nirs_spm",
    }
)


class AcquisitionAdapter:
    backend_id = "core"

    def __init__(self, outdir):
        self.outdir = Path(outdir)
        self.artifacts = ArtifactStore()


def edge_inputs(atom_id, edges, state, *, strict_sources=(), legacy_discovery_raw=None):
    """Only actual named edges can bind auxiliary inputs; duplicates fail."""
    inputs = {}
    legacy_discovery_raw = legacy_discovery_raw or {}
    for edge in edges:
        if edge.get("target") != atom_id or not edge.get("target_handle"):
            continue
        source_id = edge["source"]
        if source_id not in state:
            raise ValueError(f"INPUT_UNAVAILABLE: {source_id}")
        result = state[source_id]
        handle = edge.get("source_handle", "")
        key = edge["target_handle"]
        if source_id in strict_sources and isinstance(result, dict) and handle and handle not in result:
            raise ValueError(f"OUTPUT_UNAVAILABLE: {source_id}.{handle}")
        if handle == "data_manifest" and key == "raw_data" and source_id in legacy_discovery_raw:
            value = legacy_discovery_raw[source_id]
        elif isinstance(result, dict) and (
            (handle == "haemoglobin" and "parcels" in result)
            or (handle == "connectivity_matrix" and "node_names" in result and key == "input_data")
        ):
            # Keep labels and the measured chromophore across worker boundaries.
            value = result
        else:
            value = result[handle] if isinstance(result, dict) and handle in result else result
        if key in inputs:
            raise ValueError(f"INPUT_AMBIGUOUS: {atom_id}.{key}")
        inputs[key] = value
    return inputs


def _input(context, name, *, fallback=True):
    inputs = context.parameters.get("_inputs", {})
    value = inputs.get(name, context.raw if fallback else None)
    if isinstance(value, dict) and name in value:
        value = value[name]
    if value is None:
        raise ValueError(f"INPUT_REQUIRED: {name}")
    return value


def _parameters(context):
    """Resolve configured input paths against the executing project folder."""
    parameters = dict(context.parameters)
    base = Path(parameters.get("_base_dir", Path.cwd()))
    for key, value in parameters.items():
        if value and isinstance(value, str) and (key == "path" or key.endswith("_path") or key == "reference_dir"):
            path = Path(value).expanduser()
            parameters[key] = str(path if path.is_absolute() else base / path)
    return parameters


def _summary(value):
    import math

    import numpy as np

    from fnirs_flow.acquisition.signals import OpticalSignal

    if isinstance(value, OpticalSignal):
        return {
            "shape": list(value.data.shape),
            "stage": value.stage,
            "unit": value.unit,
            "channels": value.channels,
            "wavelengths_nm": value.wavelengths.tolist(),
            "metadata": _summary(value.metadata),
        }
    if isinstance(value, dict):
        return {str(k): _summary(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_summary(v) for v in value]
    if isinstance(value, np.ndarray):
        return _summary(value.tolist())
    if isinstance(value, np.generic):
        return _summary(value.item())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Path):
        return value.name
    return value


def _emit(context, operation, result, files=()):
    from fnirs_flow.acquisition.signals import file_hash

    directory = context.parameters.get("_outdir")
    if directory:
        out = Path(directory)
        out.mkdir(parents=True, exist_ok=True)
        report = out / f"{operation}.json"
        report.write_text(json.dumps(_summary(result), indent=2, ensure_ascii=False, allow_nan=False) + "\n")
        for path in [report, *files]:
            if hasattr(context.adapter, "artifacts"):
                context.adapter.artifacts.register(
                    ArtifactRecord(
                        artifact_id=f"{context.parameters.get('_atom_id', operation)}-{Path(path).name}",
                        step_id=context.parameters.get("_atom_id", operation),
                        artifact_type=operation,
                        path=str(path),
                        sha256=file_hash(path),
                    )
                )
    return result


def omm_reader(context):
    from fnirs_flow.acquisition.signals import read_omm

    p = _parameters(context)
    path = p.get("path") or _input(context, "file")
    signal = read_omm(
        path,
        **{
            k: v
            for k, v in p.items()
            if k in {"sidecar_policy", "event_time_source", "inf_path", "ext_path", "pat_path", "csv_path"}
        },
    )
    return _emit(
        context,
        "omm_reader",
        {
            "signal": signal,
            "mapping": signal.channels,
            "events": signal.metadata["events"],
            "wavelengths": signal.wavelengths.tolist(),
        },
    )


def dark_current_correction(context):
    from fnirs_flow.acquisition.signals import dark_correct

    return _emit(context, "dark_current_correction", {"signal": dark_correct(_input(context, "signal"))})


def intensity_validity_check(context):
    from fnirs_flow.acquisition.signals import validity

    return _emit(context, "intensity_validity_check", {"validity": validity(_input(context, "signal"))})


def select_channels(context):
    from fnirs_flow.acquisition.signals import select

    p = _parameters(context)
    report = p.get("_inputs", {}).get("validity") if p.get("selection_source", "manual") == "validity" else None
    if p.get("selection_source") == "validity" and report is None:
        raise ValueError("INPUT_REQUIRED: validity")
    signal = select(
        _input(context, "signal"),
        report=report,
        include_channels=p.get("include_channels"),
        exclude_channels=p.get("exclude_channels"),
    )
    return _emit(context, "select_channels", {"signal": signal, "mapping": signal.channels})


def brainstorm_digitize_import(context):
    from fnirs_flow.acquisition.geometry import read_digitize

    p = _parameters(context)
    points = read_digitize(
        p.get("path") or _input(context, "file"),
        **{k: v for k, v in p.items() if k in {"format", "source_unit", "source_frame"}},
    )
    return _emit(context, "brainstorm_digitize_import", {"points": points})


def assign_probe_geometry(context):
    from fnirs_flow.acquisition.geometry import build_geometry, export_nfri_inputs

    p = _parameters(context)
    inputs = p.get("_inputs", {})
    geometry = build_geometry(
        _input(context, "mapping"),
        inputs.get("points"),
        **{
            k: v
            for k, v in p.items()
            if k
            in {
                "point_mapping_path",
                "reference_labels",
                "fiducial_convention",
                "distance_source",
                "distance_mm",
                "distance_table_path",
                "channel_position_method",
            }
        },
    )
    files = []
    if p.get("export_nfri_inputs"):
        if not p.get("_outdir"):
            raise ValueError("OUTPUT_DIRECTORY_REQUIRED")
        geometry["export_aliases"] = export_nfri_inputs(geometry, p["_outdir"])
        files = [Path(p["_outdir"]) / name for name in ("origin.csv", "others.csv")]
    return _emit(context, "assign_probe_geometry", {"geometry": geometry}, files)


def _spatial_registration_result(context):
    from fnirs_flow.acquisition.registration import register_nfri
    from fnirs_flow.acquisition.spatial import (
        load_mni_coordinates,
        load_mri_normalization,
        register_mni,
        register_mri,
    )

    p = _parameters(context)
    method = p.get("method", "nfri_without_mri")
    if method == "nfri_without_mri":
        if p.get("geometry_path") and "geometry" in p.get("_inputs", {}):
            raise ValueError("REGISTRATION_GEOMETRY_AMBIGUOUS: choose a file or connected probe geometry")
        source_bytes = Path(p["geometry_path"]).read_bytes() if p.get("geometry_path") else None
        geometry = json.loads(source_bytes) if source_bytes is not None else _input(context, "geometry", fallback=False)
        result = register_nfri(geometry, p.get("reference_dir", ""))
        if source_bytes is not None:
            result["source_sha256"] = sha256(source_bytes).hexdigest()
    elif method == "mri_with_transform":
        from fnirs_flow.acquisition.signals import file_hash

        if not p.get("mri_reference_path") or not p.get("normalization_path"):
            raise ValueError("MRI_INPUTS_REQUIRED: supply MRI references and an existing normalization transform")
        source = Path(p["mri_reference_path"])
        document = json.loads(source.read_text(encoding="utf-8"))
        if document.get("unit") != "mm" or document.get("frame") != "mri_world":
            raise ValueError("MRI_REFERENCE_CONVENTION: declare MRI-world references in mm")
        matrix, metadata = load_mri_normalization(p["normalization_path"])
        result = register_mri(
            _input(context, "geometry", fallback=False),
            document["references"],
            matrix,
            p.get("reference_dir", ""),
            template_id=p.get("template_id", ""),
            correspondence=p.get("correspondence", "matched"),
            normalization_metadata=metadata,
            project_to_cortex=p.get("project_to_cortex", True),
        )
        result["mri_reference_sha256"] = file_hash(source)
    elif method == "direct_mni":
        inputs = p.get("_inputs", {})
        points = inputs.get("points")
        if p.get("mni_path") and points is not None:
            raise ValueError("MNI_INPUT_AMBIGUOUS: choose a coordinate file or connected point set")
        if points is not None:
            if points.get("source_frame") != "mni" or points.get("unit") != "mm":
                raise ValueError("MNI_POINT_FRAME_REQUIRED")
            document = {"unit": "mm", "optodes": {}, "channels": [], "source_sha256": points.get("source_sha256")}
            for point in points["points"]:
                if point["role"] in {"headshape", "hpi", "reference"}:
                    continue
                label = point["label"]
                if label.upper().startswith("CH") and label[2:].isdigit():
                    document["channels"].append({"channel_id": int(label[2:]), "xyz_mm": point["xyz_mm"]})
                elif label in document["optodes"]:
                    raise ValueError("MNI_OPTODE_DUPLICATE")
                else:
                    document["optodes"][label] = point["xyz_mm"]
            if document["optodes"] and document["channels"]:
                raise ValueError("MNI_POINT_KIND_AMBIGUOUS: use channel positions or optodes")
            if document["optodes"]:
                document["channels"] = _input(context, "mapping", fallback=False)
            else:
                document.pop("optodes")
        else:
            document = load_mni_coordinates(
                p.get("mni_path") or context.raw, mapping=inputs.get("mapping"), input_unit=p.get("mni_input_unit", "")
            )
        stage = p.get("mni_input_stage") or document.get("stage", "")
        template = p.get("template_id") or document.get("template_id", "")
        if (document.get("stage") and document["stage"] != stage) or (
            document.get("template_id") and document["template_id"] != template
        ):
            raise ValueError("MNI_IDENTITY_CONFLICT")
        result = register_mni(
            document["channels"],
            p.get("reference_dir", ""),
            input_stage=stage,
            template_id=template,
            optodes=document.get("optodes"),
            project_to_cortex=p.get("project_to_cortex", True),
        )
        result["source_sha256"] = document.get("source_sha256")
    else:
        raise ValueError("REGISTRATION_METHOD_UNAVAILABLE")
    return result


def nirs_spm_spatial_registration(context):
    from fnirs_flow.acquisition.spatial import write_registration

    p = _parameters(context)
    result = _spatial_registration_result(context)
    files = write_registration(result, p["_outdir"], formats=p.get("export_formats", ["json", "csv", "mat"]))
    return _emit(context, "nirs_spm_spatial_registration", {"registration": result, "files": files}, files)


def nirs_spm_spatial_registration_projection(context):
    from math import isfinite

    from fnirs_flow.acquisition.anatomy import label_channels, write_anatomical_labels
    from fnirs_flow.acquisition.spatial import write_registration

    p = _parameters(context)
    if p.get("project_to_cortex", True) is not True:
        raise ValueError("CORTICAL_PROJECTION_REQUIRED")
    registration = _spatial_registration_result(context)
    if registration["stage"] != "mni_cortex" or registration["unit"] != "mm":
        raise ValueError("CORTICAL_PROJECTION_REQUIRES_MNI_MM")
    if p.get("max_registration_rms_mm") is not None:
        limit = float(p["max_registration_rms_mm"])
        if not isfinite(limit) or limit <= 0:
            raise ValueError("MAX_REGISTRATION_RMS_MM: provide a positive finite fit threshold")
        rms = registration.get("reference_fit_rms_mm") or [registration.get("horn_fit", {}).get("rms_mm")]
        from numbers import Real

        if any(not isinstance(value, Real) or isinstance(value, bool) or not isfinite(value)
               or not 0 <= value <= limit for value in rms):
            raise ValueError("REGISTRATION_FIT_OUTSIDE_TOLERANCE")
    result = {"projected_mni_channels": registration}
    atlases = p.get("atlases", [])
    if atlases:
        template_id = registration["template_id"].casefold().replace("-", "_")
        if not any(marker in template_id for marker in ("mni", "icbm152", "nirs_spm_v4_r1_nfri_17")):
            raise ValueError("ANATOMY_TEMPLATE_REQUIRED: label a declared MNI-space reference template")
        result["labels"] = label_channels(registration, p.get("reference_dir", ""),
                                          atlases=atlases, radius_mm=p.get("radius_mm"))
    files = write_registration(registration, p["_outdir"], formats=p.get("export_formats", ["json", "csv", "mat"]))
    if atlases:
        files.extend(write_anatomical_labels(result["labels"], p["_outdir"]))
    return _emit(context, "nirs_spm_spatial_registration_projection", result, files)


def nirs_spm_anatomical_labeling(context):
    from fnirs_flow.acquisition.anatomy import label_channels, write_anatomical_labels
    from fnirs_flow.acquisition.signals import file_hash

    p = _parameters(context)
    registration = p.get("_inputs", {}).get("registration")
    if registration is not None and p.get("registration_path"):
        raise ValueError("ANATOMY_INPUT_AMBIGUOUS: choose a connected registration or a JSON path")
    source_hash = None
    if registration is None:
        path = Path(p.get("registration_path") or _input(context, "registration"))
        registration = json.loads(path.read_text(encoding="utf-8"))
        registration = registration.get("registration", registration)
        source_hash = file_hash(path)
    result = label_channels(
        registration, p.get("reference_dir", ""), atlases=p.get("atlases"), radius_mm=p.get("radius_mm")
    )
    if source_hash:
        result["registration_sha256"] = source_hash
    files = write_anatomical_labels(result, p["_outdir"])
    return _emit(context, "nirs_spm_anatomical_labeling", {"labels": result, "files": files}, files)


def resolve_pathlength_factors(context):
    from fnirs_flow.acquisition.geometry import pathlength_factors

    p = context.parameters
    result = pathlength_factors(
        _input(context, "wavelengths"),
        **{k: v for k, v in p.items() if k in {"mode", "values", "factor_kind", "source", "age_years", "region"}},
    )
    return _emit(context, "resolve_pathlength_factors", {"pathlength": result})


def shimadzu_native_hb(context):
    from fnirs_flow.acquisition.signals import native_hb

    return _emit(context, "shimadzu_native_hb", {"haemoglobin": native_hb(_input(context, "signal"))})


def write_snirf(context):
    from fnirs_flow.acquisition.exports import write_snirf as write

    p = context.parameters
    name = p.get("filename", "intensity.snirf")
    if Path(name).name != name or not name.endswith(".snirf"):
        raise ValueError("SNIRF_FILENAME_INVALID")
    path = Path(p["_outdir"]) / name
    write(
        _input(context, "signal"),
        path,
        geometry=p.get("_inputs", {}).get("geometry"),
        include_dark_aux=p.get("include_dark_aux", True),
        include_events=p.get("include_events", True),
    )
    return _emit(context, "write_snirf", {"file": path}, [path])


def write_nirs_spm(context):
    from fnirs_flow.acquisition.exports import write_nirs_spm as write

    p = context.parameters
    value = p.get("_inputs", {}).get("concentration")
    if value is not None and "haemoglobin" in p.get("_inputs", {}):
        raise ValueError("HB_EXPORT_AMBIGUOUS: select one input quantity")
    if value is None:
        value = _input(context, "haemoglobin")
    paths = write(value, p["_outdir"], formats=p.get("formats"))
    return _emit(context, "write_nirs_spm", {"files": paths}, paths)
