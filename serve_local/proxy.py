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


def proxy_http(handler: "BaseHTTPRequestHandler", port: int, upstream_path: str | None = None,
               extra_headers: dict[str, str] | None = None) -> None:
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
        _relay_response(handler, response, extra_headers=extra_headers)
    except urllib.error.HTTPError as exc:
        _relay_response(handler, exc, extra_headers=extra_headers)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        handler.send_error(502, "Unable to reach tool server")


def _relay_response(handler: "BaseHTTPRequestHandler", response,
                    extra_headers: dict[str, str] | None = None) -> None:
    handler.send_response(response.status)

    content_type = ""
    content_length = None
    headers_dict = getattr(response, "headers", None)
    if headers_dict:
        content_type = headers_dict.get("Content-Type", "")
        content_length = headers_dict.get("Content-Length")

    is_event_stream = "text/event-stream" in content_type.lower()

    for key, value in response.headers.items():
        lower = key.lower()
        if lower in HOP_BY_HOP_HEADERS:
            continue
        if lower == "content-length" and not content_length:
            continue
        handler.send_header(key, value)

    if extra_headers:
        for key, value in extra_headers.items():
            handler.send_header(key, value)

    # For streaming responses without explicit Content-Length, close connection on EOF
    if not content_length:
        handler.close_connection = True

    handler.end_headers()

    if handler.command == "HEAD":
        return

    # Relax socket timeout for long-lived / event-stream responses
    if is_event_stream:
        try:
            raw_sock = getattr(getattr(response, "fp", None), "raw", None)
            sock_obj = getattr(raw_sock, "_sock", None)
            if sock_obj:
                sock_obj.settimeout(None)
        except Exception:
            pass

    # Use read1 on the underlying buffered reader so chunks return immediately
    # as soon as network packets arrive, rather than blocking to fill a 64KB buffer.
    reader = getattr(response, "fp", None)
    read_func = getattr(reader, "read1", response.read) if reader else response.read

    chunk_size = 65536
    try:
        while True:
            chunk = read_func(chunk_size)
            if not chunk:
                break
            handler.wfile.write(chunk)
            handler.wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass
    finally:
        try:
            response.close()
        except Exception:
            pass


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
