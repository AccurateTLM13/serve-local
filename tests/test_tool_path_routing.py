"""Regression coverage for stable /tool/<slug>/ proxy path handling and asset fallback."""
from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

import pytest

from serve_local.api_handler import tool_upstream_path, make_handler


def test_bare_tool_route_forwards_the_upstream_root():
    assert tool_upstream_path("/tool/localhost-watchdog/") == "/"


def test_nested_tool_route_strips_only_the_tool_prefix():
    assert tool_upstream_path("/tool/localhost-watchdog/api/health") == "/api/health"


# ------------------------------------------------------------------ fallback tests


def _make_test_handler(path="/", headers=None, method="GET", body=b""):
    registry = MagicMock()
    pm = MagicMock()
    HandlerCls = make_handler(registry, pm)

    # Instantiate handler with mocked socket streams
    handler = HandlerCls.__new__(HandlerCls)
    handler.command = method
    handler.path = path
    handler.requestline = f"{method} {path} HTTP/1.1"
    handler.headers = headers or {}
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler._headers_buffer = []
    handler.close_connection = False
    handler.status_code = None
    handler.sent_headers = {}

    def mock_send_response(code, message=None):
        handler.status_code = code

    def mock_send_header(key, val):
        handler.sent_headers[key.lower()] = val

    def mock_end_headers():
        pass

    handler.send_response = mock_send_response
    handler.send_header = mock_send_header
    handler.end_headers = mock_end_headers
    return handler, registry, pm


def test_bare_tool_without_trailing_slash_redirects():
    """Verify visiting /tool/my-tool redirects with 301 to /tool/my-tool/."""
    handler, registry, pm = _make_test_handler(path="/tool/my-tool")
    registry.find_by_slug.return_value = {"slug": "my-tool", "project_key": "k", "path": MagicMock(), "manifest": {}}

    handler.do_GET()

    assert handler.status_code == 301
    assert handler.sent_headers.get("location") == "/tool/my-tool/"


def test_referer_routes_root_relative_asset_to_tool():
    """Verify requests to /assets/bundle.js with a /tool/<slug>/ Referer proxy to that tool."""
    handler, registry, pm = _make_test_handler(
        path="/assets/bundle.js",
        headers={"Referer": "http://localhost:9999/tool/my-tool/index.html", "Host": "localhost:9999"}
    )
    tool_record = {
        "slug": "my-tool",
        "project_key": "k1",
        "path": MagicMock(),
        "manifest": {"server_type": "static"},
    }
    registry.find_by_slug.return_value = tool_record
    pm.is_running.return_value = True
    pm.port_for.return_value = 8088

    with patch("serve_local.api_handler.proxy_http") as mock_proxy, \
         patch("serve_local.api_handler._wait_for_port", return_value=True):
        handler.do_GET()
        mock_proxy.assert_called_once()
        args, kwargs = mock_proxy.call_args
        assert args[1] == 8088
        assert kwargs.get("upstream_path") == "/assets/bundle.js"


def test_cookie_routes_root_relative_asset_when_no_referer():
    """Verify requests to /assets/bundle.js with _serve_local_tool cookie proxy to that tool."""
    handler, registry, pm = _make_test_handler(
        path="/src/main.tsx",
        headers={"Cookie": "_serve_local_tool=vite-tool", "Host": "localhost:9999"}
    )
    tool_record = {
        "slug": "vite-tool",
        "project_key": "k2",
        "path": MagicMock(),
        "manifest": {"server_type": "node"},
    }
    registry.find_by_slug.return_value = tool_record
    pm.is_running.return_value = True
    pm.port_for.return_value = 5173

    with patch("serve_local.api_handler.proxy_http") as mock_proxy, \
         patch("serve_local.api_handler._wait_for_port", return_value=True):
        handler.do_GET()
        mock_proxy.assert_called_once()
        args, kwargs = mock_proxy.call_args
        assert args[1] == 5173
        assert kwargs.get("upstream_path") == "/src/main.tsx"
