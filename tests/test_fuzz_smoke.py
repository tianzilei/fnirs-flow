"""Bounded randomized robustness checks for untrusted text/archive inputs."""

from __future__ import annotations

import io
import random
import string
import zipfile

from fnirs_flow.api.svg_sanitizer import sanitize_svg
from fnirs_flow.application.project_use_cases import normalize_project_relative_path
from fnirs_flow.exporters.package_policy import read_package_manifest
from fnirs_flow.infrastructure.uri import ProjectURI
from fnirs_flow.processed_hb.identity import parse_channel_number

_ALPHABET = string.ascii_letters + string.digits + "/\\\\.: _-~%\x00éß"


def _random_text(rng: random.Random, limit: int = 80) -> str:
    return "".join(rng.choice(_ALPHABET) for _ in range(rng.randrange(limit)))


def test_project_uri_fuzz_only_raises_value_error():
    rng = random.Random(20261206)
    for _ in range(300):
        value = _random_text(rng)
        try:
            parsed = ProjectURI(value)
        except ValueError:
            continue
        assert str(parsed) in {value, parsed.uri}
        assert parsed.path is not None


def test_relative_path_fuzz_fails_closed_without_unexpected_errors():
    rng = random.Random(20261207)
    for _ in range(300):
        value = _random_text(rng)
        try:
            normalize_project_relative_path(value)
        except ValueError:
            continue


def test_channel_identity_fuzz_never_raises():
    rng = random.Random(20261208)
    for _ in range(500):
        value = rng.choice([_random_text(rng, 20), rng.randrange(-10, 100), None, True, 1.5])
        assert parse_channel_number(value) is None or isinstance(parse_channel_number(value), int)


def test_svg_sanitizer_fuzz_only_rejects_expected_inputs():
    rng = random.Random(20261209)
    for _ in range(200):
        value = _random_text(rng, 200)
        try:
            cleaned = sanitize_svg(value)
        except (ValueError, TypeError):
            continue
        assert isinstance(cleaned, str)


def test_zip_manifest_fuzz_is_bounded():
    rng = random.Random(20261210)
    for _ in range(100):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            name = rng.choice(["manifest.json", "other.json", _random_text(rng, 20)])
            archive.writestr(name, _random_text(rng, 100))
        buffer.seek(0)
        with zipfile.ZipFile(buffer) as archive:
            try:
                manifest = read_package_manifest(archive)
            except ValueError:
                continue
            assert manifest is None or isinstance(manifest, dict)
