"""
HTTP and WebSocket proxy for serve-local.
"""
from __future__ import annotations

import select
import socket
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

from .constants import CONTROL_HOST, HOP_BY_HOP_HEADERS

if TYPE_CHECKING:
    from http.server import BaseHTTPRequestHandler


def proxy_http(handler: "BaseHTTPRequestHandler", port: int, upstream_path: str | None = None) -> None:
    """Forward an HTTP request to an upstream port and relay the response."""
    content_length = int(handler.headers.get("Content-Length", 0) or 0)
    body = handler.rfile.read(content_length) if content_length else None
    target_path = upstream_path if upstream_path is not None else handler.path
    upstream_url = f"http://{CONTROL_HOST}:{port}{target_path}"

    headers: dict[str, str] = {}
    for key, value in handler.headers.items():
        if key.lower() not in HOP_BY_HOP_HEADERS and key.lower() != "host":
            headers[key] = value
    headers["Host"] = f"{CONTROL_HOST}:{port}"
    headers["X-Forwarded-Host"] = handler.headers.get("Host", "")
    headers["X-Forwarded-Proto"] = "http"

    request = urllib.request.Request(
        upstream_url,
        data=body,
        headers=headers,
        method=handler.command,
    )

    try:
        response = urllib.request.urlopen(request, timeout=30)
        _relay_response(handler, response)
    except urllib.error.HTTPError as exc:
        _relay_response(handler, exc)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        handler.send_error(502, "Unable to reach tool server")


def _relay_response(handler: "BaseHTTPRequestHandler", response) -> None:
    body = response.read() if handler.command != "HEAD" else b""
    handler.send_response(response.status)

    for key, value in response.headers.items():
        lower = key.lower()
        if lower in HOP_BY_HOP_HEADERS or lower == "content-length":
            continue
        handler.send_header(key, value)

    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if body:
        try:
            handler.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return


def proxy_websocket(handler: "BaseHTTPRequestHandler", port: int) -> bool:
    """
    Tunnel a WebSocket connection to an upstream port.

    Performs the HTTP upgrade handshake via urllib then switches to a raw
    bidirectional TCP relay using select().

    Returns True if the upgrade was handled (successfully or not), False if
    we should fall through to a normal HTTP proxy.
    """
    upgrade = handler.headers.get("Upgrade", "").strip().lower()
    if upgrade != "websocket":
        return False

    # Build the upgrade request headers.
    forward_headers: dict[str, str] = {}
    for key, value in handler.headers.items():
        if key.lower() not in HOP_BY_HOP_HEADERS and key.lower() != "host":
            forward_headers[key] = value
    forward_headers["Host"] = f"{CONTROL_HOST}:{port}"

    try:
        upstream = socket.create_connection((CONTROL_HOST, port), timeout=5)
    except OSError:
        handler.send_error(502, "WebSocket upstream not reachable")
        return True

    # Send the HTTP upgrade request to the upstream TCP socket directly.
    request_line = f"{handler.command} {handler.path} HTTP/1.1\r\n"
    header_block = "".join(f"{k}: {v}\r\n" for k, v in forward_headers.items())
    upstream.sendall((request_line + header_block + "\r\n").encode("latin-1"))

    # Relay the upstream's 101 response back to the client.
    client_sock = handler.connection
    try:
        _relay_raw(client_sock, upstream)
    finally:
        upstream.close()

    return True


def _relay_raw(client: socket.socket, upstream: socket.socket, chunk: int = 65536) -> None:
    """Bidirectional byte relay between two sockets until one closes."""
    sockets = [client, upstream]
    while True:
        try:
            readable, _, exceptional = select.select(sockets, [], sockets, 30)
        except (OSError, ValueError):
            break

        if exceptional:
            break

        if not readable:
            # Timeout — send a WebSocket ping? For now just break.
            break

        for sock in readable:
            other = upstream if sock is client else client
            try:
                data = sock.recv(chunk)
            except OSError:
                return
            if not data:
                return
            try:
                other.sendall(data)
            except OSError:
                return
