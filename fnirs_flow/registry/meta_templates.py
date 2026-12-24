"""Offline, typed interfaces to literature-based ROI characterization."""

from fnirs_flow.flow.atoms import AtomPort, CapabilityManifest, MethodAtomCategory, ReadinessStatus
from fnirs_flow.flow.meta_parameters import META_OPERATIONS as META_OPERATIONS
from fnirs_flow.registry.node_library import MethodAtomTemplate

PROFILE = "nimare-0.22.1"


def _template(op, title, description, inputs, outputs, fields, reference):
    options = {k: v[3] for k, v in fields.items() if len(v) == 4}
    return MethodAtomTemplate(
        template_id=f"atom_{op}",
        name=title,
        atom_type=op,
        operation=op,
        category=MethodAtomCategory.DATA if op == "studyset_import" else MethodAtomCategory.ANALYSIS,
        description=description,
        tags=["nimare", "meta-analysis", "functional decoding", "ROI"],
        default_readiness_status=ReadinessStatus.NEEDS_ATTENTION,
        default_config={k: v[0] for k, v in fields.items()},
        parameter_options=options,
        parameter_specs={
            k: {
                "description": v[2],
                "type": v[1],
                "control": "select" if k in options else "path" if k.endswith("_path") else v[1],
            }
            for k, v in fields.items()
        },
        ports=[
            AtomPort(name=k.rstrip("?"), direction="in", schema=v, required=not k.endswith("?"))
            for k, v in inputs.items()
        ]
        + [
            AtomPort(name=k.rstrip("?"), direction="out", schema=v, required=not k.endswith("?"))
            for k, v in outputs.items()
        ],
        implementation_module="fnirs_flow.execution.meta_handlers",
        implementation_callable=op,
        implementation_status="implemented",
        dependency_profile_id=PROFILE,
        reference=reference,
        evidence_refs=[reference],
        capability_manifest=CapabilityManifest(allowed_operations=[op], network=False, shell=False),
    )


DOC = "https://nimare.readthedocs.io/en/stable/"
META_TEMPLATES = [
    _template(
        "studyset_import",
        "Import NiMARE Studyset",
        "Audit local NIMADS JSON or NeuroStore Parquet before coordinate conversion. No network access.",
        {},
        {"studyset": "StudysetRef", "texts": "StudyTextTable", "features?": "TermMatrixRef", "audit": "StudysetAudit"},
        {
            "studyset_path": ("", "text", "Project-relative NIMADS JSON file or Parquet release folder."),
            "release": ("", "text", "Identify the local reference release. Its content hash is recorded."),
            "space_policy": (
                "exclude",
                "text",
                "Reject or exclude whole analyses with unsupported coordinates.",
                ["exclude", "error"],
            ),
            "study_policy": (
                "unique_only",
                "text",
                "Keep single-analysis studies or first eligible full ID per study.",
                ["unique_only", "first_by_id"],
            ),
            "feature_group": ("", "text", "Optional prefix for existing numeric term columns, e.g. Neurosynth_TFIDF."),
        },
        DOC + "generated/nimare.studyset.Studyset.html",
    ),
    _template(
        "text_term_annotation",
        "Annotate Research Text",
        "Build study-keyed unigram and bigram counts or TF-IDF with the NiMARE stop list.",
        {"texts?": "StudyTextTable"},
        {"features": "TermMatrixRef", "audit": "TextCoverage"},
        {
            "text_path": ("", "text", "Standalone UTF-8 CSV/TSV instead of the texts input. Use id or source_id."),
            "text_column": (
                "abstract",
                "text",
                "Text field. Missing text is excluded and reported.",
                ["abstract", "title", "description"],
            ),
            "weighting": ("tfidf", "text", "Term weighting.", ["tfidf", "count"]),
            "min_df": (None, "number", "Minimum positive integer document count."),
            "max_df": (None, "number", "Maximum document fraction in (0, 1]."),
        },
        DOC + "generated/nimare.annotate.text.generate_counts.html",
    ),
    _template(
        "roi_analysis_selection",
        "Select Reference Analyses by Cortical ROI",
        "Partition the eligible studyset by a cortical channel, explicit MNI sphere or binary MNI mask.",
        {"studyset": "StudysetRef", "registration?": "SpatialRegistrationResult"},
        {"selection": "AnalysisSelection"},
        {
            "roi_mode": (
                "channel",
                "text",
                "Channel requires a verified SpatialRegistrationResult.",
                ["channel", "sphere", "mask"],
            ),
            "roi_name": ("", "text", "ROI definition and independent source or exploratory rationale."),
            "template_id": (
                "",
                "text",
                "Exact coordinate template. NFRI 17 is an approximate MNI localization.",
                ["mni152_2mm", "NIRS-SPM_v4_r1_NFRI_17"],
            ),
            "channel_id": (None, "number", "Original positive integer channel ID, for channel mode only."),
            **{a + "_mm": (None, "number", f"Cortical MNI {a} in mm, for sphere mode only.") for a in "xyz"},
            "radius_mm": (
                None,
                "number",
                "Positive query radius for point or channel. This is not optical sensitivity.",
            ),
            "mask_path": ("", "text", "Project-relative binary NIfTI mask in the declared MNI space."),
        },
        DOC + "decoding.html",
    ),
    _template(
        "roi_term_decoding",
        "Decode ROI Literature Associations",
        "Compare term prevalence in hit and background studies. Optional NiMARE tests apply to one ROI.",
        {"studyset": "StudysetRef", "selection": "AnalysisSelection", "features": "TermMatrixRef"},
        {"results": "TermDecodingTable", "audit": "DecodingAudit"},
        {
            "frequency_threshold": (None, "number", "Positive inclusive feature cutoff in the selected weighting."),
            "min_studies": (None, "number", "Minimum positive integer number of studies carrying the term."),
            "inference": (
                "descriptive",
                "text",
                "Inference requires independent studies and adequate cell counts.",
                ["descriptive", "neurosynth"],
            ),
            "prior": (None, "number", "Explicit term prior in (0, 1) for Neurosynth inference."),
            "correction": (
                "",
                "text",
                "Multiple-testing correction per direction for this ROI.",
                ["bh", "by", "bonferroni"],
            ),
        },
        DOC + "generated/nimare.decode.discrete.NeurosynthDecoder.html",
    ),
]
