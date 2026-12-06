"""Version-specifier regressions for the dependency resolver."""

from __future__ import annotations

import pytest

from fnirs_flow.dependencies.resolver import DependencyResolver


@pytest.mark.parametrize(
    ("installed", "specifier", "expected"),
    [
        ("1.9.2", "==1.9.*", True),
        ("1.10.0", "==1.9.*", False),
        ("2.2.0", "==2.2.*", True),
        ("1.9.2", ">=1.9,<1.10", True),
        ("1.10.0", ">=1.9,<1.10", False),
        ("1.9.2", "==1.9.2", True),
        ("1.9.3", "==1.9.2", False),
        ("2.0.0", ">=1.9,<3.13", True),
        ("1.9.2", ">= 1.9", True),
        ("1.9.2", "not-a-specifier", False),
    ],
)
def test_version_specifier_matching(installed, specifier, expected):
    assert DependencyResolver()._check_version_match(installed, specifier) is expected
