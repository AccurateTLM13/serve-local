"""
Config loading and hot-reload watcher for serve-local.
"""
from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .constants import CONFIG_PATH

_DEFAULT_EXCLUDE: frozenset[str] = frozenset({
    ".git", ".hg", ".svn", ".idea", ".vscode",
    "node_modules", "__pycache__", ".next", ".nuxt",
    ".venv", "venv", "dist", "build", "vendor", "coverage",
})


@dataclass
class RootConfig:
    path: str
    label: str = ""
    max_depth: int = 1


@dataclass
class ProjectConfig:
    path: str
    label: str = ""


@dataclass
class Config:
    roots: list[RootConfig] = field(default_factory=list)
    projects: list[ProjectConfig] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    tls: bool = False
    install_dir: str = ""
    config_state: str = "unknown"


def load_config(config_path: Path = CONFIG_PATH) -> Config:
    """Load and parse the serve-local config file."""
    fallback = Config(config_state="fallback")

    if not config_path.exists():
        return fallback

    try:
        with config_path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return Config(config_state="invalid")

    if not isinstance(raw, dict):
        return Config(config_state="invalid")

    roots: list[RootConfig] = []
    for entry in raw.get("roots", []):
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        roots.append(RootConfig(
            path=str(entry["path"]),
            label=str(entry.get("label") or ""),
            max_depth=_safe_int(entry.get("max_depth"), default=1),
        ))

    projects: list[ProjectConfig] = []
    for entry in raw.get("projects", []):
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        projects.append(ProjectConfig(
            path=str(entry["path"]),
            label=str(entry.get("label") or ""),
        ))

    exclude = [
        str(e).strip().lower()
        for e in raw.get("exclude", [])
        if str(e).strip()
    ]

    return Config(
        roots=roots,
        projects=projects,
        exclude=exclude,
        tls=bool(raw.get("tls", False)),
        install_dir=str(raw.get("install_dir", "")),
        config_state="config",
    )


def save_config(config_path: Path, raw_dict: dict) -> None:
    """Write a raw config dict back to disk, pretty-printed."""
    with config_path.open("w", encoding="utf-8") as fh:
        json.dump(raw_dict, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def excluded_names(config: Config) -> frozenset[str]:
    """Return the full set of excluded directory names."""
    return _DEFAULT_EXCLUDE | frozenset(e.lower() for e in config.exclude)


def _safe_int(value: object, default: int) -> int:
    try:
        return max(1, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


class ConfigWatcher:
    """
    Watches the config file for mtime changes on a background thread.
    Registered callbacks are called with the new Config on change.

    Thread-safe: config property and on_change() may be called from any thread.
    """

    def __init__(
        self,
        config_path: Path = CONFIG_PATH,
        poll_interval: float = 2.0,
    ) -> None:
        self._path = config_path
        self._interval = poll_interval
        self._lock = threading.RLock()
        self._config: Config = load_config(config_path)
        self._mtime: float = self._get_mtime()
        self._callbacks: list[Callable[[Config], None]] = []
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ public

    @property
    def config(self) -> Config:
        with self._lock:
            return self._config

    def on_change(self, callback: Callable[[Config], None]) -> None:
        """Register a callback invoked (from the watcher thread) when config changes."""
        with self._lock:
            self._callbacks.append(callback)

    def start(self) -> None:
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            name="serve-local-config-watcher",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def reload(self) -> Config:
        """Force-reload the config immediately (thread-safe)."""
        new_config = load_config(self._path)
        with self._lock:
            self._config = new_config
            self._mtime = self._get_mtime()
        return new_config

    # ----------------------------------------------------------------- private

    def _get_mtime(self) -> float:
        try:
            return self._path.stat().st_mtime
        except OSError:
            return 0.0

    def _poll_loop(self) -> None:
        while not self._stop_event.wait(self._interval):
            mtime = self._get_mtime()
            if mtime == self._mtime:
                continue
            self._mtime = mtime
            new_config = load_config(self._path)
            with self._lock:
                self._config = new_config
                callbacks = list(self._callbacks)
            for cb in callbacks:
                try:
                    cb(new_config)
                except Exception:
                    pass
