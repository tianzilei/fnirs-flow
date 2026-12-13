"""Minimal complete package inputs for tests focused on derivative handling."""

from pathlib import Path


def write_package_inputs(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("plan", "execution_dag", "adapter_manifest", "risk_register", "reproducibility_manifest"):
        path = directory / f"{name}.json"
        if not path.exists():
            path.write_text('{"atoms": []}' if name == "execution_dag" else "{}", encoding="utf-8")
