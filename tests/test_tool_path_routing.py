"""Regression coverage for stable /tool/<slug>/ proxy path handling."""

from serve_local.api_handler import tool_upstream_path


def test_bare_tool_route_forwards_the_upstream_root():
    assert tool_upstream_path("/tool/localhost-watchdog/") == "/"


def test_nested_tool_route_strips_only_the_tool_prefix():
    assert tool_upstream_path("/tool/localhost-watchdog/api/health") == "/api/health"
