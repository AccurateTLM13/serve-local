"""Tests for serve_local.config"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from serve_local.config import (
    Config,
    ConfigWatcher,
    excluded_names,
    load_config,
    save_config,
)


# ------------------------------------------------------------------ load_config


def test_load_config_missing_file(tmp_path):
    result = load_config(tmp_path / "nonexistent.json")
    assert result.config_state == "fallback"
    assert result.roots == []
    assert result.projects == []


def test_load_config_invalid_json(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("not valid { json {{{")
    result = load_config(cfg)
    assert result.config_state == "invalid"


def test_load_config_not_a_dict(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text("[1, 2, 3]")
    result = load_config(cfg)
    assert result.config_state == "invalid"


def test_load_config_valid_roots(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({
        "roots": [{"path": str(tmp_path), "label": "TestRoot", "max_depth": 3}],
        "projects": [],
        "exclude": ["vendor"],
    }))
    result = load_config(cfg)
    assert result.config_state == "config"
    assert len(result.roots) == 1
    assert result.roots[0].label == "TestRoot"
    assert result.roots[0].max_depth == 3


def test_load_config_root_as_string(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"roots": [str(tmp_path)]}))
    result = load_config(cfg)
    assert result.config_state == "config"
    assert len(result.roots) == 1
    assert result.roots[0].path == str(tmp_path)
    assert result.roots[0].max_depth == 1  # default


def test_load_config_valid_projects(tmp_path):
    cfg = tmp_path / "config.json"
    proj_path = str(tmp_path / "my-tool")
    cfg.write_text(json.dumps({"projects": [{"path": proj_path, "label": "My Tool"}]}))
    result = load_config(cfg)
    assert len(result.projects) == 1
    assert result.projects[0].label == "My Tool"


def test_load_config_tls_flag(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"tls": True}))
    result = load_config(cfg)
    assert result.tls is True


def test_load_config_exclude_lowercased(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"exclude": ["MyDir", "ANOTHER"]}))
    result = load_config(cfg)
    assert "mydir" in result.exclude
    assert "another" in result.exclude


# ------------------------------------------------------------------ excluded_names


def test_excluded_names_contains_defaults():
    cfg = Config(config_state="config")
    names = excluded_names(cfg)
    for expected in {"node_modules", ".git", "__pycache__", "dist", "build"}:
        assert expected in names


def test_excluded_names_merges_custom():
    cfg = Config(exclude=["my_vendor"], config_state="config")
    names = excluded_names(cfg)
    assert "my_vendor" in names
    assert "node_modules" in names  # default still present


# ------------------------------------------------------------------ save_config


def test_save_config_roundtrip(tmp_path):
    cfg_path = tmp_path / "config.json"
    data = {"roots": [{"path": "/tmp", "label": "Test"}], "exclude": []}
    save_config(cfg_path, data)
    assert cfg_path.exists()
    loaded = json.loads(cfg_path.read_text())
    assert loaded["roots"][0]["label"] == "Test"


# ------------------------------------------------------------------ ConfigWatcher


def test_config_watcher_initial_load(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"roots": [], "projects": []}))
    watcher = ConfigWatcher(cfg, poll_interval=0.05)
    assert watcher.config.config_state == "config"


def test_config_watcher_detects_change(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"roots": []}))

    received: list[Config] = []
    watcher = ConfigWatcher(cfg, poll_interval=0.05)
    watcher.on_change(received.append)
    watcher.start()

    try:
        time.sleep(0.05)
        cfg.write_text(json.dumps({"roots": [{"path": str(tmp_path), "max_depth": 1}]}))
        # Wait up to 1s for watcher to fire.
        deadline = time.monotonic() + 1.0
        while not received and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        watcher.stop()

    assert received, "Callback was never called after file change"
    assert received[-1].config_state == "config"
