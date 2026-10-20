"""Declarative optical acquisition and digitized-probe MethodAtoms."""

from fnirs_flow.flow.atoms import AtomPort, CapabilityManifest, MethodAtomCategory
from fnirs_flow.registry.node_library import MethodAtomTemplate


def _template(name, title, category, config, inputs, outputs, *, choices=None, descriptions=None):
    specs = {}
    for key, value in config.items():
        kind = (
            "boolean"
            if isinstance(value, bool)
            else "number"
            if isinstance(value, (float, int)) or key in {"distance_mm", "age_years", "radius_mm"}
            else "text-list"
            if key in {"reference_labels", "formats", "export_formats", "atlases"}
            else "number-list"
            if key in {"values", "include_channels", "exclude_channels"}
            else "text"
        )
        specs[key] = {
            "type": kind,
            "control": "checkbox"
            if kind == "boolean"
            else "select"
            if key in (choices or {})
            else "path"
            if key.endswith("path") or key == "reference_dir"
            else "number"
            if kind == "number"
            else "text",
            "description": (descriptions or {}).get(key, ""),
        }
    return MethodAtomTemplate(
        template_id=name,
        atom_type=name,
        operation=name,
        name=title,
        category=MethodAtomCategory(category),
        default_config=config,
        parameter_specs=specs,
        parameter_options=choices or {},
        description=title,
        ports=[AtomPort(name=p, direction="in", schema=s, required=required) for p, s, required in inputs]
        + [AtomPort(name=p, direction="out", schema=s) for p, s in outputs],
        implementation_module="fnirs_flow.execution.acquisition_handlers",
        implementation_callable=name,
        implementation_status="implemented",
        dependency_profile_id="optical-acquisition-1",
        evidence_refs=[f"acquisition:{name}"],
        tags=["acquisition", "optical", "probe"],
        metadata={"order_contract": {"allowed_downstream_categories": ["preprocessing", "validation", "export"]}}
        if name == "intensity_validity_check"
        else {"order_contract": {"allowed_upstream_categories": ["data", "preprocessing"]}}
        if name == "assign_probe_geometry"
        else {},
        reference="Verified OMM format 11 and native profile; Brainstorm POS format; NIRS-SPM v4 r1",
        capability_manifest=CapabilityManifest(allowed_operations=[name], network=False, shell=False),
    )


ACQUISITION_TEMPLATES = [
    _template(
        "omm_reader",
        "OMM Acquisition Reader",
        "data",
        {
            "path": "",
            "sidecar_policy": "auto",
            "event_time_source": "ext",
            "inf_path": "",
            "ext_path": "",
            "pat_path": "",
            "csv_path": "",
        },
        [("file", "FilePath", False)],
        [
            ("signal", "RawData"),
            ("mapping", "MeasurementMapping"),
            ("events", "EventsTable"),
            ("wavelengths", "Wavelengths"),
        ],
        choices={"sidecar_policy": ["auto", "explicit", "none"], "event_time_source": ["ext", "flags", "none"]},
    ),
    _template(
        "dark_current_correction",
        "Dark Current Correction",
        "preprocessing",
        {},
        [("signal", "RawData", True)],
        [("signal", "RawData")],
    ),
    _template(
        "intensity_validity_check",
        "Intensity Validity Check",
        "validation",
        {},
        [("signal", "RawData", True)],
        [("validity", "IntensityValidityReport")],
    ),
    _template(
        "select_channels",
        "Select Optical Channel Pairs",
        "preprocessing",
        {"selection_source": "manual", "include_channels": [], "exclude_channels": []},
        [("signal", "RawData", True), ("validity", "IntensityValidityReport", False)],
        [("signal", "RawData"), ("mapping", "MeasurementMapping")],
        choices={"selection_source": ["manual", "validity"]},
    ),
    _template(
        "brainstorm_digitize_import",
        "Brainstorm Digitize Import",
        "data",
        {"path": "", "format": "auto", "source_unit": "format", "source_frame": "unknown"},
        [("file", "FilePath", False)],
        [("points", "DigitizedProbePoints")],
        choices={
            "format": ["auto", "brainstorm_pos", "brainstorm_mat", "text"],
            "source_unit": ["format", "m", "cm", "mm"],
            "source_frame": ["unknown", "device", "brainstorm_scs", "ctf_hpi", "mni"],
        },
    ),
    _template(
        "assign_probe_geometry",
        "Assign Physical Probe Geometry",
        "data",
        {
            "distance_source": "nominal",
            "distance_mm": None,
            "distance_table_path": "",
            "point_mapping_path": "",
            "fiducial_convention": "",
            "reference_labels": ["Nz", "Iz", "AL", "AR", "Cz"],
            "channel_position_method": "midpoint",
            "export_nfri_inputs": False,
        },
        [("mapping", "MeasurementMapping", True), ("points", "DigitizedProbePoints", False)],
        [("geometry", "ProbeGeometry")],
        choices={
            "distance_source": ["nominal", "digitized", "table", "unknown"],
            "channel_position_method": ["midpoint", "digitized"],
        },
        descriptions={
            "distance_mm": "Explicit nominal source-detector separation in mm; no global distance is assumed.",
            "distance_source": "Unknown permits localization without distances; MBLL requires physical distances.",
        },
    ),
    _template(
        "nirs_spm_spatial_registration",
        "NIRS-SPM Spatial Registration",
        "data",
        {
            "reference_dir": "",
            "method": "nfri_without_mri",
            "template_id": "",
            "mri_reference_path": "",
            "normalization_path": "",
            "correspondence": "matched",
            "mni_path": "",
            "mni_input_stage": "",
            "mni_input_unit": "",
            "project_to_cortex": True,
            "export_formats": ["json", "csv", "mat"],
        },
        [
            ("geometry", "ProbeGeometry", False),
            ("mapping", "MeasurementMapping", False),
            ("points", "DigitizedProbePoints", False),
        ],
        [("registration", "SpatialRegistrationResult"), ("files", "ExportFiles")],
        choices={
            "method": ["nfri_without_mri", "mri_with_transform", "direct_mni"],
            "correspondence": ["matched", "nirsspm_permute"],
            "mni_input_stage": ["", "mni_head", "mni_cortex"],
            "mni_input_unit": ["", "mm"],
        },
        descriptions={
            "normalization_path": "Existing SPM sn.mat or declared MRI-world-mm to MNI-mm affine JSON.",
            "mri_reference_path": "JSON with unit=mm, frame=mri_world and named references.",
            "correspondence": "Matched preserves anatomical labels; legacy permutation search is explicit.",
            "template_id": "Required for direct MNI and MRI routes; identify the coordinate template.",
            "project_to_cortex": "Controls MRI/direct MNI output; NFRI always supplies head and cortex coordinates.",
        },
    ),
    _template(
        "nirs_spm_anatomical_labeling",
        "NIRS-SPM Anatomical Labeling",
        "analysis",
        {"reference_dir": "", "registration_path": "", "atlases": [], "radius_mm": None},
        [("registration", "SpatialRegistrationResult", False)],
        [("labels", "AnatomicalLabelResult"), ("files", "ExportFiles")],
        descriptions={
            "atlases": "Choose aal, brodmann_mricro, lpba40 and/or brodmann_talairach.",
            "radius_mm": "Explicit spherical radius; original NIRS-SPM UI uses 10 mm. No global radius assumed.",
            "registration_path": "Saved cortical registration JSON; use this or a connected registration port.",
        },
    ),
    _template(
        "resolve_pathlength_factors",
        "Resolve Optical Pathlength Factors",
        "data",
        {"mode": "manual", "values": [], "factor_kind": "DPF", "source": "", "age_years": None, "region": ""},
        [("wavelengths", "Wavelengths", True)],
        [("pathlength", "PathlengthFactors")],
        choices={"mode": ["manual", "scholkmann_wolf_frontal"], "factor_kind": ["DPF", "PPF"]},
    ),
    _template(
        "shimadzu_native_hb",
        "Shimadzu Native Hb Reproduction",
        "preprocessing",
        {},
        [("signal", "RawData", True)],
        [("haemoglobin", "HaemoglobinPathlengthData")],
    ),
    _template(
        "write_snirf",
        "Write Intensity SNIRF",
        "export",
        {"filename": "intensity.snirf", "include_dark_aux": True, "include_events": True},
        [("signal", "RawData", True), ("geometry", "ProbeGeometry", False)],
        [("file", "FilePath")],
    ),
    _template(
        "write_nirs_spm",
        "Write Classic NIRS-SPM Hb",
        "export",
        {"formats": ["mat", "txt"]},
        [("haemoglobin", "HaemoglobinPathlengthData", False), ("concentration", "HaemoglobinData", False)],
        [("files", "ExportFiles")],
    ),
]
