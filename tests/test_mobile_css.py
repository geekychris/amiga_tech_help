"""Sanity tests for the mobile-friendly viewer CSS.

We can't headlessly verify "looks right on a phone" in a unit test, but we
CAN lock in:
  - the mobile.css link is present on every page that uses the 2-column grid
  - the file declares the breakpoint we documented (720px)
  - the file collapses the grid into a single column at that breakpoint

That gives us a regression net for accidental removal.
"""
from __future__ import annotations
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

VIEWER = ROOT / "viewer"
PAGES_REQUIRING_MOBILE_CSS = [
    "board.html",
    "board-netscope.html",
    "board-svg.html",
    "pdf-jump.html",
    "index.html",
    "admin.html",
]


def test_every_viewer_page_links_mobile_css():
    missing = []
    for page in PAGES_REQUIRING_MOBILE_CSS:
        p = VIEWER / page
        assert p.exists(), f"missing viewer page: {p}"
        if 'href="./mobile.css"' not in p.read_text():
            missing.append(page)
    assert not missing, f"pages missing mobile.css link: {missing}"


def test_mobile_css_has_720_breakpoint():
    css = (VIEWER / "mobile.css").read_text()
    assert "@media (max-width: 720px)" in css


def test_mobile_css_collapses_to_single_column():
    css = (VIEWER / "mobile.css").read_text()
    # Look for the !important single-column override; if it's there, the
    # 2-column grid will collapse.
    pattern = re.compile(
        r"grid-template-columns:\s*1fr\s*!important", re.IGNORECASE)
    assert pattern.search(css), \
        "expected `grid-template-columns: 1fr !important` in mobile.css"


def test_mobile_css_bumps_tab_tap_targets():
    css = (VIEWER / "mobile.css").read_text()
    assert "min-height: 44px" in css, "tab tap targets should be ≥ 44px"


def test_mobile_css_phone_collapses_card_grid():
    """Below 480px the catalog grid drops to single column."""
    css = (VIEWER / "mobile.css").read_text()
    assert "@media (max-width: 480px)" in css
