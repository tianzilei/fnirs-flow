"""Offline bibliography for the procedures described in execution reports."""

from __future__ import annotations

import re
from typing import NamedTuple


class Reference(NamedTuple):
    label: str
    publication: str
    doi: str


REFERENCES = {
    "nimare": Reference(
        "Salo et al., 2023", "NiMARE: Neuroimaging Meta-Analysis Research Environment. Aperture Neuro.",
        "10.52294/001c.87681",
    ),
    "neurosynth": Reference(
        "Yarkoni et al., 2011", "Large-scale automated synthesis of human functional neuroimaging data. "
        "Nature Methods, 8, 665–670.", "10.1038/nmeth.1635",
    ),
    "mne_nirs": Reference(
        "Gramfort et al., 2013", "MEG and EEG data analysis with MNE-Python. Frontiers in Neuroscience, 7, 267.",
        "10.3389/fnins.2013.00267",
    ),
    "cedalion": Reference(
        "Middell et al., 2026", "Cedalion tutorial: a Python-based framework for comprehensive analysis of "
        "multimodal fNIRS and DOT from the lab to the everyday world. Neurophotonics, 13, S32602.",
        "10.1117/1.NPh.13.S3.S32602",
    ),
    "sci": Reference(
        "Pollonini et al., 2016", "PHOEBE: a method for real time mapping of optodes-scalp coupling in functional "
        "near-infrared spectroscopy. Biomedical Optics Express, 7, 5104–5119.", "10.1364/BOE.7.005104",
    ),
    "tddr": Reference(
        "Fishburn et al., 2019", "Temporal Derivative Distribution Repair (TDDR): A motion correction method "
        "for fNIRS. NeuroImage, 184, 171–179.", "10.1016/j.neuroimage.2018.09.025",
    ),
    "wavelet": Reference(
        "Molavi & Dumont, 2012", "Wavelet-based motion artifact removal for functional near-infrared "
        "spectroscopy. Physiological Measurement, 33, 259–270.", "10.1088/0967-3334/33/2/259",
    ),
    "spline": Reference(
        "Scholkmann et al., 2010", "How to detect and reduce movement artifacts in near-infrared imaging "
        "using moving standard deviation and spline interpolation. Physiological Measurement, 31, 649–662.",
        "10.1088/0967-3334/31/5/004",
    ),
    "mbll": Reference(
        "Kocsis et al., 2006", "The modified Beer-Lambert law revisited. Physics in Medicine & Biology, "
        "51, N91–N98.", "10.1088/0031-9155/51/5/N02",
    ),
    "aide": Reference(
        "Pinti et al., 2017", "A novel GLM-based method for the Automatic IDentification of functional Events "
        "(AIDE) in fNIRS data recorded in naturalistic environments. NeuroImage, 155, 291–304.",
        "10.1016/j.neuroimage.2017.05.001",
    ),
    "cbsi": Reference(
        "Cui et al., 2010", "Functional near infrared spectroscopy (NIRS) signal improvement based on negative "
        "correlation between oxygenated and deoxygenated hemoglobin dynamics. NeuroImage, 49, 3039–3046.",
        "10.1016/j.neuroimage.2009.11.050",
    ),
    "short": Reference(
        "Gagnon et al., 2012", "Short separation channel location impacts the performance of short channel "
        "regression in NIRS. NeuroImage, 59, 2518–2528.", "10.1016/j.neuroimage.2011.08.095",
    ),
    "glover": Reference(
        "Glover, 1999", "Deconvolution of impulse response in event-related BOLD fMRI. NeuroImage, "
        "9, 416–429.", "10.1006/nimg.1998.0419",
    ),
    "glm": Reference(
        "Schroeter et al., 2004", "Towards a standard analysis for functional near-infrared imaging. "
        "NeuroImage, 21, 283–290.", "10.1016/j.neuroimage.2003.09.054",
    ),
    "fdr_bh": Reference(
        "Benjamini & Hochberg, 1995", "Controlling the False Discovery Rate: A Practical and Powerful Approach "
        "to Multiple Testing. Journal of the Royal Statistical Society: Series B, 57, 289–300.",
        "10.1111/j.2517-6161.1995.tb02031.x",
    ),
    "ar_irls": Reference(
        "Barker et al., 2013", "Autoregressive model based algorithm for correcting motion and serially "
        "correlated errors in fNIRS. Biomedical Optics Express, 4, 1366–1379.", "10.1364/BOE.4.001366",
    ),
}
_BY_DOI = {ref.doi.casefold(): ref for ref in REFERENCES.values()}
_DOI = re.compile(r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[-._\w/]+)", re.I)
_PMID = re.compile(r"pmid:\s*(\d{1,9})", re.I)


class Bibliography:
    """List references in first-use order and keep supplied IDs distinct from verified entries."""

    def __init__(self) -> None:
        self.entries: dict[str, str] = {}

    def cite(self, method: str = "", supplied: tuple[str, ...] = ()) -> str:
        links: dict[str, str] = {}
        if method in REFERENCES:
            ref = REFERENCES[method]
            links[ref.doi.casefold()] = ref.doi
        for item in supplied:
            if match := _DOI.fullmatch(item.strip()):
                doi = match[1].rstrip(".")
                if known := _BY_DOI.get(doi.casefold()):
                    doi = known.doi
                links.setdefault(doi.casefold(), doi)
            elif match := _PMID.fullmatch(item.strip()):
                links[f"PMID {match[1]}"] = f"PMID {match[1]}"
        labels = []
        for identifier in links.values():
            if identifier.startswith("PMID "):
                url = f"https://pubmed.ncbi.nlm.nih.gov/{identifier[5:]}/"
                label = identifier
                text = "Identifier supplied by the workflow."
            else:
                url = f"https://doi.org/{identifier}"
                known = _BY_DOI.get(identifier.casefold())
                label = known.label if known else "DOI " + identifier
                text = f"{label}. {known.publication}" if known else "Identifier supplied by the workflow."
            self.entries.setdefault(url.casefold(), f"{text} {url}")
            labels.append(label)
        return " (" + ", ".join(labels) + ")" if labels else ""

    def section(self) -> str:
        if not self.entries:
            return "References\n\nNo bibliographic identifiers were available for the recorded steps."
        return "References\n\n" + "\n\n".join(self.entries.values())
