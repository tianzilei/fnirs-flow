"""XSS-bypass regressions for the generated-SVG sanitizer."""

from __future__ import annotations

import pytest

from fnirs_flow.api.svg_sanitizer import sanitize_svg


@pytest.mark.parametrize(
    ("payload", "forbidden"),
    [
        ('<svg><a/onmouseover="alert(1)"/></svg>', "onmouseover"),
        ("<svg><image/onerror=alert(1)></svg>", "onerror"),
        ("<svg><script>alert(1)</script></svg>", "<script"),
        ("<svg><script>alert(1)", "<script"),
        ('<svg><a href="javascript:alert(1)"/></svg>', "javascript:"),
        ('<svg><path style="background:url(javascript:1)"/></svg>', "javascript:"),
    ],
)
def test_event_handlers_scripts_and_unsafe_urls_are_removed(payload, forbidden):
    sanitized = sanitize_svg(payload)

    assert forbidden.lower() not in sanitized.lower()


def test_anchor_only_urls_are_preserved():
    sanitized = sanitize_svg('<svg><path href="#gradient-1"/></svg>')

    assert 'href="#gradient-1"' in sanitized
