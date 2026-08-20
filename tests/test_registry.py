"""Tests for serve_local.registry"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from serve_local.registry import (
    Registry,
    find_entry_file,
    find_html_files,
    project_key,
    slugify,
)


# ------------------------------------------------------------------ helpers


def _make_watcher(tmp_path):
    """Build a minimal ConfigWatcher-like mock."""
    from serve_local.config import Config, RootConfig
    mock = MagicMock()
    mock.config = Config(
        roots=[RootConfig(path=str(tmp_path), max_depth=1)],
        projects=[],
        exclude=[],
        config_state="config",
    )
    mock.on_change = MagicMock()
    return mock


# ------------------------------------------------------------------ slugify


@pytest.mark.parametrize("value, expected", [
    ("My Tool", "my-tool"),
    ("  hello world  ", "hello-world"),
    ("", "tool"),
    (None, "tool"),
    ("123-abc", "123-abc"),
    ("Hello___World", "hello-world"),
    ("UPPER CASE", "upper-case"),
])
def test_slugify(value, expected):
    assert slugify(value) == expected


# ------------------------------------------------------------------ project_key


def test_project_key_is_stable(tmp_path):
    key1 = project_key(tmp_path)
    key2 = project_key(tmp_path)
    assert key1 == key2


def test_project_key_different_paths_differ(tmp_path):
    a = tmp_path / "toolA"
    b = tmp_path / "toolB"
    a.mkdir()
    b.mkdir()
    assert project_key(a) != project_key(b)


def test_project_key_format(tmp_path):
    key = project_key(tmp_path)
    # Should be slug-hashsuffix, at least 3 chars long.
    assert "-" in key
    assert len(key) > 5


# ------------------------------------------------------------------ find_html_files


def test_find_html_files_basic(tmp_path):
    (tmp_path / "index.html").write_text("<html/>")
    (tmp_path / "about.html").write_text("<html/>")
    (tmp_path / "readme.txt").write_text("text")
    result = find_html_files(tmp_path, frozenset())
    assert "index.html" in result
    assert "about.html" in result
    assert "readme.txt" not in result


def test_find_html_files_excludes_dirs(tmp_path):
    excl_dir = tmp_path / "node_modules"
    excl_dir.mkdir()
    (excl_dir / "secret.html").write_text("<html/>")
    result = find_html_files(tmp_path, frozenset({"node_modules"}))
    assert "node_modules/secret.html" not in result


def test_find_html_files_sorted(tmp_path):
    (tmp_path / "z.html").write_text("")
    (tmp_path / "a.html").write_text("")
    result = find_html_files(tmp_path, frozenset())
    assert result == sorted(result, key=str.lower)


# ------------------------------------------------------------------ find_entry_file


def test_find_entry_file_manifest_override(tmp_path):
    (tmp_path / "other.html").write_text("")
    (tmp_path / "special.html").write_text("")
    result = find_entry_file(tmp_path, {"entry_file": "special.html"}, frozenset())
    assert result == "special.html"


def test_find_entry_file_prefers_index(tmp_path):
    (tmp_path / "a.html").write_text("")
    (tmp_path / "index.html").write_text("")
    result = find_entry_file(tmp_path, {}, frozenset())
    assert result == "index.html"


def test_find_entry_file_fallback_to_first(tmp_path):
    (tmp_path / "b.html").write_text("")
    (tmp_path / "a.html").write_text("")
    result = find_entry_file(tmp_path, {}, frozenset())
    # Should be alphabetically first.
    assert result == "a.html"


def test_find_entry_file_no_html(tmp_path):
    (tmp_path / "README.md").write_text("")
    result = find_entry_file(tmp_path, {}, frozenset())
    assert result == ""


# ------------------------------------------------------------------ Registry


def test_registry_find_by_ref_unknown(tmp_path):
    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)
    assert registry.find_by_ref("nonexistent-slug") is None


def test_registry_find_by_ref_empty_string(tmp_path):
    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)
    assert registry.find_by_ref("") is None


def test_registry_discovers_html_project(tmp_path):
    tool_dir = tmp_path / "my-tool"
    tool_dir.mkdir()
    (tool_dir / "index.html").write_text("<html/>")

    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)
    records = registry.project_records()
    names = [r["path"].name for r in records]
    assert "my-tool" in names


def test_registry_slug_conflict_detected(tmp_path):
    """Two different dirs that resolve to the same slug should be flagged."""
    (tmp_path / "my-tool").mkdir()
    (tmp_path / "my-tool" / "index.html").write_text("")
    # Second dir with the same slug via manifest id.
    tool2 = tmp_path / "tool2"
    tool2.mkdir()
    (tool2 / "index.html").write_text("")
    (tool2 / "tool-manifest.json").write_text('{"id": "my-tool"}')

    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)
    records = registry.project_records()
    conflicted = [r for r in records if r["slug"] == "my-tool"]
    assert all(r["slug_conflict"] for r in conflicted)


def test_registry_cache_is_used(tmp_path):
    tool_dir = tmp_path / "cached-tool"
    tool_dir.mkdir()
    (tool_dir / "index.html").write_text("")

    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)

    records1 = registry.project_records()
    records2 = registry.project_records()
    # Both calls should return equal results; the second hits the cache.
    assert [r["project_key"] for r in records1] == [r["project_key"] for r in records2]


def test_registry_invalidate_clears_cache(tmp_path):
    watcher = _make_watcher(tmp_path)
    registry = Registry(watcher)
    registry.project_records()  # populate cache
    registry.invalidate()
    # Internal cache should be cleared.
    assert registry._cached is None
