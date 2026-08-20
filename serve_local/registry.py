"""
Project discovery and registry for serve-local.

Handles scanning configured roots, reading tool manifests, deduplication,
slug generation, and short-lived caching so every HTTP request doesn't
re-read the filesystem.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import SERVE_LOCAL_DIR

if TYPE_CHECKING:
    from .config import Config

_CACHE_TTL = 3.0  # seconds


def slugify(value: object) -> str:
    raw = str(value or "").strip().lower()
    raw = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    return raw or "tool"


def project_key(project_path: Path) -> str:
    normalized = os.path.normcase(str(project_path.resolve()))
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:10]
    return f"{slugify(project_path.name)}-{digest}"


class Registry:
    """
    Discovers and describes project directories.

    Thread-safe. Results are cached for _CACHE_TTL seconds and invalidated
    immediately when invalidate() is called (e.g. on config hot-reload).
    """

    def __init__(self, config_watcher) -> None:  # ConfigWatcher
        self._watcher = config_watcher
        self._lock = threading.Lock()
        self._cached: list[dict] | None = None
        self._cached_at: float = 0.0

        # Automatically invalidate the cache when the config changes.
        config_watcher.on_change(lambda _cfg: self.invalidate())

    # ------------------------------------------------------------------ public

    def invalidate(self) -> None:
        with self._lock:
            self._cached = None

    def project_records(self) -> list[dict]:
        """Return a list of project record dicts (cached)."""
        with self._lock:
            now = time.monotonic()
            if self._cached is not None and (now - self._cached_at) < _CACHE_TTL:
                return list(self._cached)

        records = self._build_records()
        with self._lock:
            self._cached = records
            self._cached_at = time.monotonic()
        return list(records)

    def find_by_ref(self, project_ref: str) -> dict | None:
        """Resolve a project_key, folder name, or slug to a record."""
        project_ref = str(project_ref or "").strip()
        if not project_ref:
            return None

        records = self.project_records()

        for record in records:
            if record["project_key"] == project_ref:
                return record

        name_matches = [r for r in records if r["path"].name == project_ref]
        if len(name_matches) == 1:
            return name_matches[0]

        slug_matches = [r for r in records if r["slug"] == project_ref]
        if len(slug_matches) == 1:
            return slug_matches[0]

        return None

    def find_by_slug(self, slug: str) -> dict | None:
        matches = [r for r in self.project_records() if r["slug"] == slug]
        return matches[0] if len(matches) == 1 else None

    # ----------------------------------------------------------------- private

    def _build_records(self) -> list[dict]:
        config = self._watcher.config
        from .config import excluded_names
        excl = excluded_names(config)

        candidates: list[tuple[Path, str, str]] = []
        seen_paths: set[str] = set()

        def add(path: Path, source_label: str, source_type: str) -> None:
            if not path or not path.is_dir():
                return
            resolved = path.resolve()
            if resolved == SERVE_LOCAL_DIR:
                return
            key = os.path.normcase(str(resolved))
            if key in seen_paths:
                return
            if not _is_project_dir(resolved):
                return
            seen_paths.add(key)
            candidates.append((resolved, source_label, source_type))

        for root_cfg in config.roots:
            from .config import _safe_int, RootConfig
            root_path = _resolve_path(root_cfg.path)
            if not root_path or not root_path.is_dir():
                continue
            label = root_cfg.label or (root_path.name or "Root")
            depth = _safe_int(root_cfg.max_depth, default=1)
            for project_path in _discover_root_projects(root_path, depth, excl):
                add(project_path, label, "root")

        for proj_cfg in config.projects:
            project_path = _resolve_path(proj_cfg.path)
            if not project_path:
                continue
            label = proj_cfg.label or (project_path.name or "Explicit project")
            add(project_path, label, "explicit")

        # Legacy fallback: scan the parent of serve-local itself.
        if not candidates and config.config_state != "config":
            legacy_root = SERVE_LOCAL_DIR.parent
            for project_path in _discover_root_projects(legacy_root, 1, excl):
                add(project_path, "Legacy workspace", "fallback")

        records: list[dict] = []
        slug_counts: dict[str, int] = {}

        for item, source_label, source_type in candidates:
            manifest, manifest_state = _read_manifest(item)
            slug = slugify(manifest.get("id") or item.name)
            pkey = project_key(item)
            slug_counts[slug] = slug_counts.get(slug, 0) + 1
            records.append({
                "path": item,
                "manifest": manifest,
                "manifest_state": manifest_state,
                "slug": slug,
                "project_key": pkey,
                "source_label": source_label,
                "source_type": source_type,
            })

        for record in records:
            record["slug_conflict"] = slug_counts[record["slug"]] > 1

        return records


# ------------------------------------------------------------------ helpers


def _resolve_path(value: object) -> Path | None:
    raw = os.path.expandvars(os.path.expanduser(str(value or "").strip()))
    if not raw:
        return None
    try:
        return Path(raw).resolve()
    except OSError:
        return Path(raw).absolute()


def _read_manifest(project_path: Path) -> tuple[dict, str]:
    manifest_path = project_path / "tool-manifest.json"
    if not manifest_path.exists():
        return {}, "legacy"
    try:
        import json
        with manifest_path.open("r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        if not isinstance(manifest, dict):
            return {}, "invalid"
        return manifest, "manifest"
    except (OSError, Exception):
        return {}, "invalid"


def _is_project_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    if (path / "tool-manifest.json").is_file():
        return True
    try:
        return any(
            child.is_file() and child.suffix.lower() in {".html", ".htm"}
            for child in path.iterdir()
        )
    except OSError:
        return False


def _discover_root_projects(
    root_path: Path,
    max_depth: int,
    excluded_names: frozenset[str],
) -> list[Path]:
    discovered: list[Path] = []

    def walk(parent: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            children = sorted(
                [child for child in parent.iterdir() if child.is_dir()],
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return
        for child in children:
            if child.resolve() == SERVE_LOCAL_DIR:
                continue
            if child.name.startswith(".") or child.name.lower() in excluded_names:
                continue
            if _is_project_dir(child):
                discovered.append(child.resolve())
                continue
            if depth < max_depth:
                walk(child, depth + 1)

    walk(root_path.resolve(), 1)
    return discovered


def find_html_files(project_path: Path, excl: frozenset[str]) -> list[str]:
    """Return sorted list of relative HTML file paths within a project."""
    html_files: list[str] = []
    for current_root, dirs, files in os.walk(project_path):
        current_path = Path(current_root)
        dirs[:] = [
            name for name in dirs
            if name.lower() not in excl
            and not name.startswith(".")
            and (current_path / name).resolve() != SERVE_LOCAL_DIR
        ]
        for filename in files:
            if not filename.lower().endswith((".html", ".htm")):
                continue
            file_path = current_path / filename
            try:
                relative = file_path.relative_to(project_path)
            except ValueError:
                continue
            html_files.append(relative.as_posix())
    return sorted(set(html_files), key=str.lower)


def find_entry_file(
    project_path: Path,
    manifest: dict,
    excl: frozenset[str],
) -> str:
    configured = str(manifest.get("entry_file", "")).strip()
    if configured:
        return configured.replace("\\", "/").lstrip("/")

    root_html = sorted(
        [f for f in project_path.iterdir() if f.is_file() and f.suffix.lower() in {".html", ".htm"}],
        key=lambda p: p.name.lower(),
    )

    # Prefer index.html over other names (but not version-suffixed files).
    for f in root_html:
        if f.name.lower() == "index.html":
            return f.name

    if root_html:
        return root_html[0].name

    html_files = find_html_files(project_path, excl)
    return html_files[0] if html_files else ""
