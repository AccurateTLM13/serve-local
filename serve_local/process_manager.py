"""
Process lifecycle manager for serve-local.

Responsibilities:
- Start / stop / restart project servers (static and node).
- Capture stdout/stderr into per-tool ring buffers.
- Auto-restart crashed processes (unless disabled in manifest).
- Persist running state across launcher restarts.
- Port pinning via manifest `preferred_port` field.
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import (
    CONTROL_HOST,
    BASE_PROJECT_PORT,
    STATE_PATH,
    SERVE_LOCAL_DIR,
)
from .sse import broker

if TYPE_CHECKING:
    from .registry import Registry

_LOG_LINES = 500          # ring buffer depth per tool
_WATCHDOG_INTERVAL = 5.0  # seconds between crash checks


class ProcessManager:
    """Thread-safe manager for tool server subprocesses."""

    def __init__(self, registry: "Registry") -> None:
        self._registry = registry
        self._lock = threading.Lock()
        # project_key → {port, process, project_path, project_name, crash_count, log}
        self._active: dict[str, dict] = {}
        self._crash_counts: dict[str, int] = collections.defaultdict(int)
        self._logs: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=_LOG_LINES))
        self._watchdog_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    # ------------------------------------------------------------------ public

    def start_watchdog(self) -> None:
        self._stop_event.clear()
        self._watchdog_thread = threading.Thread(
            target=self._watchdog_loop,
            name="serve-local-watchdog",
            daemon=True,
        )
        self._watchdog_thread.start()

    def stop_watchdog(self) -> None:
        self._stop_event.set()

    def start(self, project_ref: str) -> dict | None:
        self.prune()
        record = self._registry.find_by_ref(project_ref)
        if not record:
            return None

        pkey = record["project_key"]
        with self._lock:
            if pkey in self._active:
                return self._active[pkey]
            self._crash_counts[pkey] = 0

        return self._spawn(record)

    def stop(self, project_ref: str) -> None:
        pkey = self._resolve_key(project_ref)
        if not pkey:
            return
        with self._lock:
            info = self._active.pop(pkey, None)
        if info:
            _terminate(info["process"])
        broker.publish("server_stopped", {"project_key": pkey})

    def restart(self, project_ref: str) -> dict | None:
        self.stop(project_ref)
        return self.start(project_ref)

    def is_running(self, project_key: str) -> bool:
        with self._lock:
            return project_key in self._active

    def port_for(self, project_key: str) -> int | None:
        with self._lock:
            info = self._active.get(project_key)
            return info["port"] if info else None

    def crash_count(self, project_key: str) -> int:
        with self._lock:
            if project_key in self._crash_counts:
                return self._crash_counts[project_key]
            info = self._active.get(project_key)
            return info.get("crash_count", 0) if info else 0

    def get_logs(self, project_key: str, last_n: int = 200) -> list[str]:
        with self._lock:
            if project_key in self._logs and len(self._logs[project_key]) > 0:
                return list(self._logs[project_key])[-last_n:]
            info = self._active.get(project_key)
            if info and "log" in info:
                return list(info["log"])[-last_n:]
            return []

    def _append_log(self, project_key: str, line: str) -> None:
        with self._lock:
            self._logs[project_key].append(line)
        broker.publish("log_line", {"project_key": project_key, "line": line})

    def prune(self) -> None:
        """Remove entries whose subprocess has already exited."""
        with self._lock:
            dead = [k for k, v in self._active.items() if v["process"].poll() is not None]
            for k in dead:
                self._active.pop(k)

    def shutdown_all(self) -> None:
        self.stop_watchdog()
        with self._lock:
            items = list(self._active.items())
            self._active.clear()
        for _key, info in items:
            _terminate(info["process"])
        self._save_state([])

    def save_state(self) -> None:
        with self._lock:
            entries = [
                {"project_key": k, "project_path": v["project_path"], "project_name": v["project_name"]}
                for k, v in self._active.items()
            ]
        self._save_state(entries)

    def restore_state(self) -> None:
        """Re-spawn servers that were running when the launcher last shut down."""
        if not STATE_PATH.exists():
            return
        try:
            with STATE_PATH.open("r", encoding="utf-8") as fh:
                entries = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return

        for entry in entries:
            pkey = entry.get("project_key")
            if pkey:
                self.start(pkey)

    # ----------------------------------------------------------------- private

    def _resolve_key(self, project_ref: str) -> str | None:
        with self._lock:
            if project_ref in self._active:
                return project_ref
        record = self._registry.find_by_ref(project_ref)
        return record["project_key"] if record else None

    def _spawn(self, record: dict) -> dict | None:
        project_path: Path = record["path"]
        manifest: dict = record["manifest"]
        pkey: str = record["project_key"]

        server_type = str(manifest.get("server_type", "static")).lower()
        from .registry import find_entry_file
        from .config import excluded_names
        excl = excluded_names(self._registry._watcher.config)
        entry_file = find_entry_file(project_path, manifest, excl)

        if server_type == "static" and not entry_file:
            return None

        port = self._pick_port(manifest)
        if port is None:
            return None

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            if server_type == "node":
                proc = self._spawn_node(manifest, project_path, port, creationflags)
            else:
                proc = self._spawn_static(project_path, port, creationflags)
        except (OSError, ValueError):
            return None

        with self._lock:
            log = self._logs[pkey]
        info = {
            "port": port,
            "process": proc,
            "project_path": str(project_path),
            "project_name": project_path.name,
            "crash_count": self._crash_counts.get(pkey, 0),
            "log": log,
        }

        with self._lock:
            self._active[pkey] = info

        # Pipe stdout/stderr into the ring buffer on a daemon thread.
        if proc.stdout:
            threading.Thread(
                target=_pipe_logs,
                args=(proc.stdout, self, pkey),
                daemon=True,
                name=f"logs-{pkey[:16]}",
            ).start()

        broker.publish("server_started", {"project_key": pkey, "port": port})
        return info

    def _spawn_static(
        self, project_path: Path, port: int, creationflags: int
    ) -> subprocess.Popen:
        cmd = [
            sys.executable, "-c",
            (
                "from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler\n"
                "import sys\n"
                "class H(SimpleHTTPRequestHandler):\n"
                "  def log_message(self, f, *a): pass\n"
                "  def end_headers(self):\n"
                "    self.send_header('Cross-Origin-Opener-Policy','same-origin')\n"
                "    self.send_header('Cross-Origin-Embedder-Policy','credentialless')\n"
                "    self.send_header('Access-Control-Allow-Origin','*')\n"
                "    super().end_headers()\n"
                "ThreadingHTTPServer(('127.0.0.1',int(sys.argv[1])),H).serve_forever()\n"
            ),
            str(port),
        ]
        return subprocess.Popen(
            cmd,
            cwd=str(project_path),
            creationflags=creationflags,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def _spawn_node(
        self, manifest: dict, project_path: Path, port: int, creationflags: int
    ) -> subprocess.Popen:
        command = manifest.get("command", "node")
        args = [_replace_tokens(a, port, project_path) for a in manifest.get("args", [])]
        env = os.environ.copy()
        for k, v in manifest.get("environment", {}).items():
            env[str(k)] = _replace_tokens(v, port, project_path)
        # Inject any stored env vars.
        try:
            from .env_store import EnvStore
            stored = EnvStore().get_all(str(project_path))
            env.update(stored)
        except Exception:
            pass
        return subprocess.Popen(
            [command, *args],
            cwd=str(project_path),
            env=env,
            creationflags=creationflags,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )

    def _pick_port(self, manifest: dict) -> int | None:
        preferred = manifest.get("preferred_port")
        if preferred:
            try:
                p = int(preferred)
                if _port_available(p):
                    return p
            except (TypeError, ValueError):
                pass

        with self._lock:
            used = {v["port"] for v in self._active.values()}

        port = BASE_PROJECT_PORT
        while port in used or not _port_available(port):
            port += 1
            if port > 65000:
                return None
        return port

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(_WATCHDOG_INTERVAL):
            self._check_crashes()

    def _check_crashes(self) -> None:
        with self._lock:
            snapshot = list(self._active.items())

        for pkey, info in snapshot:
            if info["process"].poll() is None:
                continue  # still running

            record = self._registry.find_by_ref(pkey)
            if not record:
                with self._lock:
                    self._active.pop(pkey, None)
                continue

            auto_restart = bool(record["manifest"].get("auto_restart", True))
            max_restarts = int(record["manifest"].get("max_restarts", 5))

            with self._lock:
                self._crash_counts[pkey] = self._crash_counts.get(pkey, info.get("crash_count", 0)) + 1
                crash_count = self._crash_counts[pkey]
                self._active.pop(pkey, None)

            if not auto_restart:
                broker.publish("server_crashed", {"project_key": pkey, "crash_count": crash_count, "auto_restart": False})
                continue

            if crash_count > max_restarts:
                self._append_log(
                    pkey,
                    f"[serve-local] Circuit breaker: tool crashed {crash_count} times. "
                    f"Auto-restart halted (limit: {max_restarts}). Restart manually after fixing."
                )
                broker.publish(
                    "server_crashed",
                    {"project_key": pkey, "crash_count": crash_count, "auto_restart": False, "circuit_breaker": True}
                )
                continue

            broker.publish("server_crashed", {"project_key": pkey, "crash_count": crash_count, "auto_restart": True})

            new_info = self._spawn(record)
            if new_info:
                with self._lock:
                    self._active[pkey] = new_info
                    self._active[pkey]["crash_count"] = crash_count
            else:
                broker.publish("server_crashed", {"project_key": pkey, "crash_count": crash_count, "auto_restart": False})

    @staticmethod
    def _save_state(entries: list[dict]) -> None:
        try:
            with STATE_PATH.open("w", encoding="utf-8") as fh:
                json.dump(entries, fh, indent=2)
        except OSError:
            pass


# ------------------------------------------------------------------ helpers


def _replace_tokens(value: object, port: int, project_path: Path) -> str:
    return str(value).replace("{{PORT}}", str(port)).replace("{{PROJECT_PATH}}", str(project_path))


def _port_available(port: int) -> bool:
    import socket as _socket
    with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
        try:
            s.bind((CONTROL_HOST, port))
            return True
        except OSError:
            return False


def _terminate(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        killed_tree = False
        pid = getattr(proc, "pid", None)
        if sys.platform == "win32" and isinstance(pid, int):
            try:
                res = subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                killed_tree = (res.returncode == 0)
            except Exception:
                killed_tree = False

        if not killed_tree:
            proc.terminate()

        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()


def _pipe_logs(stream, pm_or_log, pkey: str) -> None:
    """Read lines from a subprocess stream into a ring buffer."""
    try:
        for line in stream:
            try:
                text = line.decode("utf-8", errors="replace").rstrip()
            except AttributeError:
                text = str(line).rstrip()
            if hasattr(pm_or_log, "_append_log"):
                pm_or_log._append_log(pkey, text)
            else:
                pm_or_log.append(text)
                broker.publish("log_line", {"project_key": pkey, "line": text})
    except (OSError, ValueError):
        pass
