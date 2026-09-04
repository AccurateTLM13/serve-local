"""Tests for serve_local.proxy HTTP streaming and WebSocket handling."""
from __future__ import annotations

import io
import queue
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from unittest.mock import MagicMock, patch

import pytest

from serve_local.proxy import proxy_http, _relay_response


class _DummyHandler:
    """Mock BaseHTTPRequestHandler for testing proxy_http."""
    def __init__(self, command="GET", path="/", headers=None, body=b""):
        self.command = command
        self.path = path
        self.headers = headers or {}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status = None
        self.response_headers = {}
        self.close_connection = False
        self.error = None

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.response_headers[key.lower()] = value

    def end_headers(self):
        pass

    def send_error(self, code, message=None):
        self.error = (code, message)


# ------------------------------------------------------------------ upstream helpers


class _MockUpstreamServer:
    def __init__(self, handler_cls):
        from http.server import ThreadingHTTPServer
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ------------------------------------------------------------------ tests


def test_proxy_http_forwards_standard_response():
    """Verify normal GET request relays status, headers, and body."""
    class StandardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "16")
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')

        def log_message(self, *args):
            pass

    upstream = _MockUpstreamServer(StandardHandler)
    try:
        handler = _DummyHandler(command="GET", path="/api/test")
        proxy_http(handler, upstream.port)

        assert handler.status == 200
        assert handler.response_headers.get("content-type") == "application/json"
        assert handler.wfile.getvalue() == b'{"status": "ok"}'
    finally:
        upstream.stop()


def test_proxy_http_head_request_omits_body():
    """Verify HEAD request does not write a response body."""
    class StandardHandler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", "100")
            self.end_headers()

        def log_message(self, *args):
            pass

    upstream = _MockUpstreamServer(StandardHandler)
    try:
        handler = _DummyHandler(command="HEAD", path="/file.txt")
        proxy_http(handler, upstream.port)

        assert handler.status == 200
        assert handler.wfile.getvalue() == b""
    finally:
        upstream.stop()


def test_proxy_http_streams_sse_without_hanging():
    """Verify streaming/SSE responses stream in chunks without waiting for EOF."""
    first_sent = threading.Event()
    finish_stream = threading.Event()

    class SSEHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            self.wfile.write(b"data: first\n\n")
            self.wfile.flush()
            first_sent.set()

            # Wait for signal before sending second event
            finish_stream.wait(timeout=3)
            try:
                self.wfile.write(b"data: second\n\n")
                self.wfile.flush()
            except Exception:
                pass

        def log_message(self, *args):
            pass

    upstream = _MockUpstreamServer(SSEHandler)
    try:
        handler = _DummyHandler(command="GET", path="/events")

        proxy_thread = threading.Thread(target=proxy_http, args=(handler, upstream.port), daemon=True)
        proxy_thread.start()

        # Wait until first event is sent upstream
        assert first_sent.wait(timeout=3), "Upstream did not send first event in time"

        # Give proxy a fraction of a second to stream the first chunk to handler.wfile
        time.sleep(0.15)
        initial_body = handler.wfile.getvalue()

        # The first event MUST have arrived at handler.wfile BEFORE the upstream stream finishes!
        assert b"data: first" in initial_body, "SSE event must stream immediately without waiting for EOF"

        # Signal upstream to send second event and complete
        finish_stream.set()
        proxy_thread.join(timeout=3)

        assert b"data: second" in handler.wfile.getvalue()
    finally:
        upstream.stop()


def test_proxy_http_chunks_large_response():
    """Verify response is read in chunks and flushed rather than loaded in one shot."""
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.headers = {"Content-Type": "application/octet-stream", "Content-Length": "131072"}
    mock_response.fp = None

    # Return two 64KB chunks then empty bytes
    chunk1 = b"A" * 65536
    chunk2 = b"B" * 65536
    mock_response.read.side_effect = [chunk1, chunk2, b""]

    handler = _DummyHandler(command="GET")
    _relay_response(handler, mock_response)

    assert mock_response.read.call_count == 3
    call_args = [call[0] for call in mock_response.read.call_args_list if call[0]]
    assert len(call_args) >= 1 and isinstance(call_args[0][0], int), (
        "response.read() must be called with chunk size, not unbuffered"
    )
    assert handler.wfile.getvalue() == chunk1 + chunk2


def test_proxy_http_uses_read1_when_fp_available():
    """Verify proxy uses read1 on response.fp for immediate non-blocking streaming."""
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.headers = {"Content-Type": "text/event-stream"}
    mock_fp = MagicMock()
    mock_response.fp = mock_fp

    chunk1 = b"data: test\n\n"
    mock_fp.read1.side_effect = [chunk1, b""]

    handler = _DummyHandler(command="GET")
    _relay_response(handler, mock_response)

    assert mock_fp.read1.call_count == 2
    assert handler.wfile.getvalue() == chunk1
