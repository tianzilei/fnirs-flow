"""Typed, persisted producers accepted by the project data export Atom."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExportType:
    producer_operation: str
    port: str
    schema: str
    artifact_type: str
    suffix: str
    filename: str = ""
    result_port: tuple[str, str] | None = None

    def accepts_port(self, name: str, schema: str | None = None) -> bool:
        ports = [(self.port, self.schema)]
        if self.result_port:
            ports.append(self.result_port)
        return any(name == port and (schema is None or schema == port_schema) for port, port_schema in ports)


EXPORT_TYPES = {
    "channel_csv": ExportType(
        "channel_output",
        "channel_csv",
        "CSVFile",
        "ChannelResults",
        ".csv",
        result_port=("channel_results", "ChannelResults"),
    ),
    "channel_json": ExportType(
        "channel_output",
        "channel_csv",
        "CSVFile",
        "ChannelResults",
        ".json",
        result_port=("channel_results", "ChannelResults"),
    ),
    "roi_csv": ExportType(
        "roi_output", "roi_csv", "CSVFile", "ROIResults", ".csv", result_port=("roi_results", "ROIResults")
    ),
    "roi_json": ExportType(
        "roi_output", "roi_csv", "CSVFile", "ROIResults", ".json", result_port=("roi_results", "ROIResults")
    ),
    "group_summary_csv": ExportType(
        "group_summary", "group_csv", "CSVFile", "GroupSummaryTable", ".csv", "group_summary.csv"
    ),
    "methods_md": ExportType("methods_report", "methods_md", "MarkdownFile", "ScientificReport", ".md"),
    "methods_section_md": ExportType(
        "methods_report_generation", "output_data", "MethodsReportSection", "ScientificReport", ".md"
    ),
    "checklist_json": ExportType("reporting_checklist", "report", "Report", "ScientificReport", ".json"),
    "risk_register_json": ExportType("risk_register", "risk_report", "RiskRegister", "ScientificReport", ".json"),
    "surface_projection_csv": ExportType(
        "nirs_spm_surface_projection",
        "nirsspm_projected_mni",
        "ProjectedMNIChannels",
        "NirsspmSurfaceProjection",
        ".csv",
    ),
}


def export_type(value: object) -> ExportType:
    if not isinstance(value, str) or value not in EXPORT_TYPES:
        choices = ", ".join(EXPORT_TYPES)
        raise ValueError(f"DATA_EXPORT_TYPE_INVALID: set artifact_type to one of {choices}.")
    return EXPORT_TYPES[value]
