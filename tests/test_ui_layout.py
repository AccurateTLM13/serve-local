"""Regression tests for index.html responsive layout and alignment."""

from pathlib import Path
import re


def _load_index_html() -> str:
    html_path = Path(__file__).resolve().parent.parent / "index.html"
    assert html_path.exists(), "index.html must exist"
    return html_path.read_text(encoding="utf-8")


def test_main_content_has_full_width_styling():
    """Verify .main-content fills .app-body width so child .shell elements center properly."""
    content = _load_index_html()
    # .main-content must have explicit full-width / flex expansion
    assert re.search(r"\.main-content\s*\{[^}]*width:\s*100%", content), (
        ".main-content must have width: 100% so it does not shrink-wrap and pull content to the left"
    )


def test_registry_table_spans_full_width():
    """Verify .registry-table is width 100% so columns expand across the container."""
    content = _load_index_html()
    assert re.search(r"\.registry-table\s*\{[^}]*width:\s*100%", content), (
        ".registry-table must have width: 100% to fill its container"
    )


def test_brand_prevents_text_wrapping():
    """Verify .brand does not break 'serve-local' across lines on mobile."""
    content = _load_index_html()
    assert re.search(r"\.brand\s*\{[^}]*white-space:\s*nowrap", content), (
        ".brand must specify white-space: nowrap to prevent awkward multi-line break on mobile"
    )


def test_split_mode_registry_table_handles_narrow_column():
    """Verify split mode handles registry-table min-width in 380px sidebar."""
    content = _load_index_html()
    assert re.search(r"body\.split-mode\s+\.registry-table\s*\{[^}]*min-width:\s*0", content), (
        "body.split-mode .registry-table must reset min-width to 0 so the 380px column does not overflow"
    )


def test_mobile_media_query_handles_nav_overflow():
    """Verify responsive media queries protect against mobile topnav overflow."""
    content = _load_index_html()
    # Must hide or adapt non-essential items on narrow screens
    assert "signal-nav" in content
    assert re.search(r"@media\s*\([^)]*max-width:[^)]*\)\s*\{[^}]*\.signal-nav\s*\{[^}]*display:\s*none", content), (
        ".signal-nav should be hidden on smaller screens to prevent topnav overflow"
    )
