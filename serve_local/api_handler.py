"""
HTTP request handler for serve-local's control server.

Routing only — all real work is delegated to Registry, ProcessManager,
and the proxy helpers. Handler instances are created per-request by
ThreadingHTTPServer.
"""
from __future__ import annotations

import json
import queue
import socket
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .constants import (
    CONTROL_HOST,
    CONTROL_PORT,
    SERVE_LOCAL_DIR,
)
from .proxy import proxy_http, proxy_websocket
from .registry import find_html_files, find_entry_file, slugify
from .sse import broker


def tool_upstream_path(path: str) -> str:
    """Strip `/tool/<slug>` while preserving the upstream root path."""
    parts = path.split("/", 3)
    remainder = parts[3] if len(parts) > 3 else ""
    return "/" + remainder if remainder else "/"


def make_handler(registry, process_manager):
    """
    Return a LauncherAPIHandler class bound to the given registry and
    process_manager. Using a factory avoids globals while staying compatible
    with the stdlib HTTP server's class-based instantiation.
    """
    from .config import excluded_names

    class LauncherAPIHandler(SimpleHTTPRequestHandler):
        _registry = registry
        _pm = process_manager

        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(SERVE_LOCAL_DIR), **kwargs)

        def log_message(self, format, *args):  # noqa: A002
            pass  # Suppress per-request noise.

        # --------------------------------------------------------- dispatch

        def do_GET(self):
            if self._route_subdomain():
                return
            parsed = urlsplit(self.path)
            if parsed.path == "/api/status":
                self._send_json(self._build_status())
                return
            if parsed.path == "/api/events":
                self._handle_sse()
                return
            if parsed.path.startswith("/api/logs/"):
                self._handle_logs(parsed.path)
                return
            if parsed.path.startswith("/tool/"):
                self._handle_tool_path(parsed.path, parsed.query)
                return
            if self._route_tool_fallback():
                return
            self._serve_ui()

        def do_HEAD(self):
            if self._route_subdomain():
                return
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/tool/"):
                self._handle_tool_path(parsed.path, parsed.query)
                return
            if self._route_tool_fallback():
                return
            self._serve_ui()

        def do_POST(self):
            if self._route_subdomain():
                return
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/tool/"):
                self._handle_tool_path(parsed.path, parsed.query)
                return
            if parsed.path == "/api/env":
                self._handle_env_set()
                return
            if parsed.path not in {"/api/start", "/api/stop", "/api/restart"}:
                self.send_error(404)
                return
            data = self._read_json()
            ref = data.get("project")
            if ref:
                sub = parsed.path.lstrip("/api/")
                endpoint = parsed.path[5:]  # strip /api/
            if parsed.path in {"/api/start", "/api/stop", "/api/restart"}:
                data = self._read_json()
                ref = data.get("project")
                if ref:
                    endpoint = parsed.path[5:]  # strip /api/
                    if endpoint == "start":
                        self._pm.start(ref)
                    elif endpoint == "stop":
                        self._pm.stop(ref)
                    elif endpoint == "restart":
                        self._pm.restart(ref)
                broker.publish("registry_changed")
                self._send_json(self._build_status())
                return
            if self._route_tool_fallback():
                return
            self.send_error(404)

        def do_PUT(self):
            self._forward_or_404()

        def do_PATCH(self):
            self._forward_or_404()

        def do_DELETE(self):
            self._forward_or_404()

        def do_OPTIONS(self):
            if self._route_subdomain():
                return
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/tool/"):
                self._handle_tool_path(parsed.path, parsed.query)
                return
            if self._route_tool_fallback():
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.end_headers()

        # -------------------------------------------------------- UI / SSE

        def _serve_ui(self):
            if self.command == "HEAD":
                super().do_HEAD()
            else:
                super().do_GET()

        def _handle_sse(self):
            q = broker.subscribe()
            # Send the response manually — do NOT call self.end_headers() from
            # the parent as it would add CORS headers in a Content-Length style
            # response, breaking the streaming connection.
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Access-Control-Allow-Origin", "*")
            # Intentionally bypass parent's end_headers to avoid Content-Length.
            self._headers_buffer.append(b"\r\n")
            self.flush_headers()

            # Push initial heartbeat so the client knows the connection is live.
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
            except OSError:
                broker.unsubscribe(q)
                return

            try:
                while True:
                    try:
                        payload = q.get(timeout=25)
                        self.wfile.write(payload.encode())
                        self.wfile.flush()
                    except queue.Empty:
                        # Heartbeat to keep the connection alive through proxies.
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                broker.unsubscribe(q)

        # ------------------------------------------------------------ logs

        def _handle_logs(self, path: str):
            parts = path.split("/")
            if len(parts) < 4 or not parts[3]:
                self.send_error(404)
                return
            pkey = parts[3]
            lines = self._pm.get_logs(pkey)
            self._send_json({"project_key": pkey, "lines": lines})

        # --------------------------------------------------------- env vars

        def _handle_env_set(self):
            data = self._read_json()
            project_path = data.get("project_path")
            key = data.get("key")
            value = data.get("value")
            if not (project_path and key and value is not None):
                self.send_error(400, "project_path, key and value required")
                return
            from .env_store import EnvStore
            EnvStore().set(project_path, key, value)
            self._send_json({"ok": True})

        # -------------------------------------------- stable subdomain routing

        def _route_subdomain(self) -> bool:
            host = self.headers.get("Host", "").split(":", 1)[0].strip().lower()
            if not (host.endswith(".localhost") and host != "localhost"):
                return False
            slug = host[:-10].strip(".")
            if not slug:
                return False

            record = self._registry.find_by_slug(slug)
            if not record:
                self.send_error(404, "Unknown or conflicting tool id")
                return True

            self._serve_tool(record, self.path, via_subdomain=True)
            return True

        def _handle_tool_path(self, path: str, query: str):
            parts = path.split("/", 3)
            if len(parts) < 3 or not parts[2]:
                self.send_error(404, "Tool id required")
                return

            # Redirect /tool/<slug> (no trailing slash) to /tool/<slug>/
            # so relative paths in HTML resolve properly under /tool/<slug>/
            if len(parts) == 3 and not path.endswith("/"):
                location = f"{path}/" + (f"?{query}" if query else "")
                self.send_response(301)
                self.send_header("Location", location)
                self.end_headers()
                return

            slug = slugify(parts[2])
            record = self._registry.find_by_slug(slug)
            if not record:
                self.send_error(404, "Unknown or conflicting tool id")
                return

            upstream_path = tool_upstream_path(path)
            self._serve_tool(record, self.path, upstream_path=upstream_path, via_subdomain=False, query=query)

        def _serve_tool(self, record: dict, raw_path: str, *, via_subdomain: bool,
                        upstream_path: str | None = None, query: str = ""):
            project_path: Path = record["path"]
            manifest: dict = record["manifest"]
            pkey: str = record["project_key"]
            server_type = str(manifest.get("server_type", "static")).lower()

            from .config import excluded_names
            excl = excluded_names(self._registry._watcher.config)
            entry_file = find_entry_file(project_path, manifest, excl)

            default_route = str(manifest.get("default_route", "")).strip()
            if not default_route:
                default_route = f"/{entry_file}" if server_type == "static" and entry_file else "/"
            if not default_route.startswith("/"):
                default_route = "/" + default_route

            parsed = urlsplit(raw_path)
            effective_path = upstream_path if upstream_path is not None else parsed.path

            # Redirect bare / to default_route.
            if effective_path in ("/", "") and default_route not in ("/", ""):
                location = default_route + (f"?{query}" if query else "")
                if not via_subdomain:
                    slug = record["slug"]
                    location = f"/tool/{slug}{location}"
                self.send_response(302)
                self.send_header("Location", location)
                if not via_subdomain and record.get("slug"):
                    self.send_header("Set-Cookie", f"_serve_local_tool={record['slug']}; Path=/; SameSite=Lax")
                self.end_headers()
                return

            # Ensure tool is running.
            info = None
            if self._pm.is_running(pkey):
                info = {"port": self._pm.port_for(pkey)}
            elif bool(manifest.get("auto_start_on_access", True)):
                self._pm.start(pkey)
                if self._pm.is_running(pkey):
                    info = {"port": self._pm.port_for(pkey)}

            if not info:
                self.send_error(503, "Tool could not be started")
                return

            if not _wait_for_port(info["port"]):
                self.send_error(502, "Tool server did not become reachable")
                return

            # WebSocket upgrade?
            if proxy_websocket(self, info["port"]):
                return

            # Plain HTTP proxy.
            extra_headers = {}
            if not via_subdomain and record.get("slug"):
                extra_headers["Set-Cookie"] = f"_serve_local_tool={record['slug']}; Path=/; SameSite=Lax"
            proxy_http(self, info["port"], upstream_path=effective_path, extra_headers=extra_headers)

        def _route_tool_fallback(self) -> bool:
            """
            Route un-prefixed asset requests (e.g. /assets/app.js, /@vite/client, /api/data)
            originating from path-routed tools using Referer header or session cookie.
            """
            parsed = urlsplit(self.path)
            raw_path = parsed.path

            # Never hijack serve-local control plane routes or UI root
            if raw_path in {"", "/", "/index.html"}:
                return False
            if raw_path.startswith("/tool/"):
                return False
            if raw_path in {"/api/status", "/api/events", "/api/env", "/api/start", "/api/stop", "/api/restart"}:
                return False
            if raw_path.startswith("/api/logs/"):
                return False

            slug = None
            # 1. Try Referer header (e.g. http://localhost:9999/tool/my-slug/...)
            referer = self.headers.get("Referer", "")
            if referer:
                ref_parts = urlsplit(referer)
                if "/tool/" in ref_parts.path:
                    sub = ref_parts.path.split("/tool/", 1)[1]
                    slug_candidate = sub.split("/", 1)[0].strip()
                    if slug_candidate:
                        slug = slugify(slug_candidate)

            # 2. Try _serve_local_tool cookie
            if not slug:
                cookie_header = self.headers.get("Cookie", "")
                if "_serve_local_tool=" in cookie_header:
                    for part in cookie_header.split(";"):
                        part = part.strip()
                        if part.startswith("_serve_local_tool="):
                            cookie_val = part.split("=", 1)[1].strip()
                            if cookie_val:
                                slug = slugify(cookie_val)
                            break

            if not slug:
                return False

            record = self._registry.find_by_slug(slug)
            if not record:
                return False

            self._serve_tool(record, self.path, upstream_path=self.path, via_subdomain=False, query=parsed.query)
            return True

        # ------------------------------------------- multi-verb forward helper

        def _forward_or_404(self):
            if self._route_subdomain():
                return
            parsed = urlsplit(self.path)
            if parsed.path.startswith("/tool/"):
                self._handle_tool_path(parsed.path, parsed.query)
                return
            if self._route_tool_fallback():
                return
            self.send_error(404)

        # ---------------------------------------------- status payload builder

        def _build_status(self) -> dict:
            self._pm.prune()
            config = self._registry._watcher.config
            from .config import excluded_names
            excl = excluded_names(config)
            projects = []

            for record in self._registry.project_records():
                item: Path = record["path"]
                manifest = record["manifest"]
                manifest_state = record["manifest_state"]
                slug = record["slug"]
                slug_conflict = record["slug_conflict"]
                pkey = record["project_key"]

                is_running = self._pm.is_running(pkey)
                port = self._pm.port_for(pkey)
                crash_count = self._pm.crash_count(pkey)
                html_files = find_html_files(item, excl)
                entry_file = find_entry_file(item, manifest, excl)
                server_type = str(manifest.get("server_type", "static")).lower()

                default_route = str(manifest.get("default_route", "")).strip()
                if not default_route:
                    default_route = f"/{entry_file}" if server_type == "static" and entry_file else "/"
                if not default_route.startswith("/"):
                    default_route = "/" + default_route

                stable_origin = f"http://localhost:{CONTROL_PORT}/tool/{slug}"
                stable_url = "" if slug_conflict else stable_origin + default_route

                # Env prompts: which keys are missing?
                from .env_store import EnvStore
                env_store = EnvStore()
                missing_env = env_store.missing_keys(str(item), manifest)

                projects.append({
                    "name": item.name,
                    "project_key": pkey,
                    "id": slug,
                    "display_name": manifest.get("display_name", item.name),
                    "description": manifest.get("description", ""),
                    "version": str(manifest.get("version", "")),
                    "category": manifest.get("category", "Uncategorized"),
                    "tags": manifest.get("tags", []),
                    "icon": manifest.get("icon", ""),
                    "pinned": bool(manifest.get("pinned", False)),
                    "running": is_running,
                    "port": port,
                    "crash_count": crash_count,
                    "entry_file": entry_file,
                    "html_count": len(html_files),
                    "html_files": html_files,
                    "default_route": default_route,
                    "stable_origin": stable_origin,
                    "stable_url": stable_url,
                    "launch_routes": manifest.get("launch_routes", []),
                    "embedded": bool(manifest.get("embedded", False)),
                    "server_type": server_type,
                    "manifest_state": manifest_state,
                    "slug_conflict": slug_conflict,
                    "auto_start_on_access": bool(manifest.get("auto_start_on_access", True)),
                    "preferred_port": manifest.get("preferred_port"),
                    "env_prompt": manifest.get("env_prompt", []),
                    "missing_env": missing_env,
                    "source_label": record["source_label"],
                    "source_type": record["source_type"],
                    "project_path": str(item),
                })

            projects.sort(key=lambda p: (
                not p["pinned"],
                p["source_label"].lower(),
                p["category"].lower(),
                p["display_name"].lower(),
            ))

            return {
                "projects": projects,
                "control_port": CONTROL_PORT,
                "running_count": sum(1 for p in projects if p["running"]),
                "total_count": len(projects),
                "config_state": config.config_state,
                "config_path": str(from_constants()),
            }

        # ------------------------------------------------- response helpers

        def end_headers(self):
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "credentialless")
            self.send_header("Access-Control-Allow-Origin", "*")
            super().end_headers()

        def _send_json(self, payload: object, status: int = 200):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = self.rfile.read(length) if length else b"{}"
            try:
                return json.loads(body.decode("utf-8")) if body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {}

    return LauncherAPIHandler


def from_constants():
    from .constants import CONFIG_PATH
    return CONFIG_PATH


def _wait_for_port(port: int, retries: int = 30, delay: float = 0.1) -> bool:
    for _ in range(retries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.1)
            if s.connect_ex((CONTROL_HOST, port)) == 0:
                return True
        time.sleep(delay)
    return False
