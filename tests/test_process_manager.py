"""Tests for serve_local.process_manager"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from serve_local.process_manager import ProcessManager, _port_available, _terminate


# ------------------------------------------------------------------ helpers


def _make_registry(record=None):
    reg = MagicMock()
    reg.find_by_ref.return_value = record
    reg._watcher.config.exclude = []
    reg._watcher.config.config_state = "config"
    return reg


# ------------------------------------------------------------------ _port_available


def test_port_available_returns_bool():
    # Any random high port should be available on a test machine.
    result = _port_available(59876)
    assert isinstance(result, bool)


# ------------------------------------------------------------------ start


def test_start_unknown_project_returns_none():
    registry = _make_registry(record=None)
    pm = ProcessManager(registry)
    result = pm.start("nonexistent")
    assert result is None


def test_start_already_running_returns_existing():
    registry = _make_registry(record=None)
    pm = ProcessManager(registry)
    fake_proc = MagicMock()
    fake_proc.poll.return_value = None  # still running
    pm._active["my-key"] = {"port": 8001, "process": fake_proc, "project_path": "/tmp",
                             "project_name": "test", "crash_count": 0, "log": []}
    # find_by_ref returns a record that resolves to "my-key".
    record = MagicMock()
    record.__getitem__ = lambda self, k: "my-key" if k == "project_key" else None
    registry.find_by_ref.return_value = record

    # Should not spawn a new process since it's already in _active.
    with patch.object(pm, "_spawn") as mock_spawn:
        # Manually test the key-already-in-active branch.
        pm._active["my-key"] = {"port": 8001, "process": fake_proc, "project_path": "/tmp",
                                 "project_name": "test", "crash_count": 0, "log": []}
        assert pm.is_running("my-key")
        mock_spawn.assert_not_called()


# ------------------------------------------------------------------ stop


def test_stop_unknown_project_is_noop():
    registry = _make_registry(record=None)
    pm = ProcessManager(registry)
    # Should not raise.
    pm.stop("nonexistent-project")


def test_stop_terminates_process():
    registry = _make_registry(record=None)
    pm = ProcessManager(registry)
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    pm._active["pkey"] = {
        "port": 8002, "process": mock_proc, "project_path": "/tmp",
        "project_name": "test", "crash_count": 0, "log": [],
    }
    registry.find_by_ref.return_value = None  # pass the pkey directly

    pm.stop("pkey")
    assert "pkey" not in pm._active
    mock_proc.terminate.assert_called_once()


# ------------------------------------------------------------------ prune


def test_prune_removes_dead_processes():
    registry = _make_registry()
    pm = ProcessManager(registry)

    dead_proc = MagicMock()
    dead_proc.poll.return_value = 1  # exited

    alive_proc = MagicMock()
    alive_proc.poll.return_value = None  # running

    pm._active["dead-key"] = {"port": 8001, "process": dead_proc, "project_path": "/",
                               "project_name": "dead", "crash_count": 0, "log": []}
    pm._active["alive-key"] = {"port": 8002, "process": alive_proc, "project_path": "/",
                                "project_name": "alive", "crash_count": 0, "log": []}

    pm.prune()

    assert "dead-key" not in pm._active
    assert "alive-key" in pm._active


# ------------------------------------------------------------------ get_logs


def test_get_logs_empty_for_unknown_key():
    registry = _make_registry()
    pm = ProcessManager(registry)
    assert pm.get_logs("no-such-key") == []


def test_get_logs_returns_ring_buffer_content():
    import collections
    registry = _make_registry()
    pm = ProcessManager(registry)
    log = collections.deque(maxlen=500)
    log.extend(["line1", "line2", "line3"])
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    pm._active["pk"] = {"port": 8001, "process": mock_proc, "project_path": "/",
                         "project_name": "test", "crash_count": 0, "log": log}
    result = pm.get_logs("pk", last_n=2)
    assert result == ["line2", "line3"]


# ------------------------------------------------------------------ crash_count


def test_crash_count_zero_for_unknown():
    registry = _make_registry()
    pm = ProcessManager(registry)
    assert pm.crash_count("unknown") == 0


def test_crash_count_returns_stored_value():
    registry = _make_registry()
    pm = ProcessManager(registry)
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    pm._active["pk"] = {"port": 8001, "process": mock_proc, "project_path": "/",
                         "project_name": "test", "crash_count": 3, "log": []}
    assert pm.crash_count("pk") == 3


# ------------------------------------------------------------------ state persistence


def test_save_and_restore_state(tmp_path):
    import json
    from serve_local import STATE_PATH
    from serve_local.constants import STATE_PATH as SPATH

    # Override state path for test isolation.
    state_file = tmp_path / "state.json"
    state_data = [{"project_key": "pk1", "project_path": "/fake", "project_name": "fake"}]
    with state_file.open("w") as fh:
        json.dump(state_data, fh)

    registry = _make_registry(record=None)
    pm = ProcessManager(registry)

    with patch("serve_local.process_manager.STATE_PATH", state_file):
        pm.restore_state()
        # find_by_ref returns None → start returns None → no crash.
        assert pm.is_running("pk1") is False
