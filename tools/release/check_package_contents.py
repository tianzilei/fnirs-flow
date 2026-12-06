"""Reject research, audit, or test artifacts from Python distributions."""

from __future__ import annotations

import argparse
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

forbidden = (
    "research/", "scripts/", "docs/", "test-artifacts/", "outputs/", "webui/", "generated/", "tools/", "tests/",
)
required = (
    "fnirs_flow/resources/schemas/fnirs_flow.schema.json",
    "fnirs_flow/registry/methodatom_lib/method_atoms.csv",
    "fnirs_flow/resources/registry/node_templates.json",
    "fnirs_flow/resources/registry/common_parameters.json",
    "fnirs_flow/resources/webui/dist/index.html",
)


def normalized_sdist_names(names: list[str]) -> list[str]:
    return [str(PurePosixPath(*PurePosixPath(name).parts[1:])) for name in names]


def check_names(label: str, names: list[str]) -> None:
    unexpected = [
        name
        for name in names
        if (name.startswith(forbidden) and (label, name) != ("sdist", "tests/package_blackbox.py"))
        or any(
            part.startswith("._") or part in {".DS_Store", "__pycache__", ".tmp"}
            for part in PurePosixPath(name).parts
        )
    ]
    if unexpected:
        raise SystemExit(f"Unexpected {label} contents:\n" + "\n".join(unexpected))
    missing = [name for name in required if name not in names]
    webui_assets_missing = not any(name.startswith("fnirs_flow/resources/webui/dist/assets/") for name in names)
    if missing or webui_assets_missing:
        details = [*missing]
        if webui_assets_missing:
            details.append("fnirs_flow/resources/webui/dist/assets/")
        raise SystemExit(f"Required runtime resources are missing from {label}: " + ", ".join(details))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"), help="Directory containing both build artifacts")
    args = parser.parse_args()
    wheels = sorted(args.dist_dir.glob("*.whl"))
    sdists = sorted(args.dist_dir.glob("*.tar.gz"))
    if not wheels or not sdists:
        parser.error(f"Expected a wheel and sdist in {args.dist_dir}")
    with zipfile.ZipFile(wheels[-1]) as archive:
        check_names("wheel", archive.namelist())
    with tarfile.open(sdists[-1], "r:gz") as archive:
        check_names("sdist", normalized_sdist_names(archive.getnames()))
    print(f"Package contents verified for {wheels[-1].name} and {sdists[-1].name}.")


if __name__ == "__main__":
    main()
