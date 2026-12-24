"""Local recording identities and the exact companions used by native readers."""

from __future__ import annotations

from pathlib import Path

NATIVE_ROLES = {".nirs": "raw_matlab_nirs", ".hdr": "raw_nirx"}


def nirx_stem(header: Path) -> str:
    """Aurora writes <run>_config.hdr beside <run>.wl1, <run>.wl2 and <run>.tri."""
    stem = header.stem.removesuffix("_config")
    if stem not in {"", ".", "..", header.stem} and header.with_suffix(".json").is_file():
        return stem
    return header.stem


def has_nirx_wavelengths(header: Path) -> bool:
    stem = nirx_stem(header)
    return all(header.with_name(stem + ext).is_file() for ext in (".wl1", ".wl2"))


def native_files(path: Path) -> list[Path]:
    """Also used for preview hashes and immutable copies. Never follow indirect sidecars."""
    paths = [path]
    if path.suffix.lower() not in NATIVE_ROLES:
        return paths
    folder = path.parent
    conditions = folder / "Conditions"
    stem = nirx_stem(path) if path.suffix.lower() == ".hdr" else path.stem
    candidates = [folder / (stem + ".evt"), conditions / (stem + "_cond.dat"), conditions / (stem + ".evt")]
    if path.suffix.lower() == ".hdr":
        candidates.append(folder / (stem + ".nirs"))
        candidates.extend(p for p in folder.iterdir() if not p.name.startswith(".") and p.name.endswith(
            (".hdr", ".inf", ".set", ".tpl", ".wl1", ".wl2", "config.txt", "probeInfo.mat",
             ".tri", "config.json", "description.json", ".dat")))
    for p in sorted(set(candidates)):
        if p != path and p.is_file():
            if p.is_symlink() or not p.resolve().is_relative_to(folder.resolve()) or p.parent.is_symlink():
                raise ValueError("NATIVE_SIDECAR: indirect file outside the recording is not supported")
            paths.append(p)
    return paths
