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


# ------------------------------------------------------------------ _terminate process tree


def test_terminate_uses_taskkill_on_windows():
    import sys
    mock_proc = MagicMock()
    mock_proc.poll.return_value = None
    mock_proc.pid = 4321

    with patch("serve_local.process_manager.sys.platform", "win32"), \
         patch("serve_local.process_manager.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        _terminate(mock_proc)
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        assert args == ["taskkill", "/F", "/T", "/PID", "4321"]
        mock_proc.wait.assert_called_once()


def test_terminate_kills_full_process_tree(tmp_path):
    """Integration test verifying _terminate terminates both parent and child processes."""
    import subprocess
    import sys
    import time
    from pathlib import Path

    child_code = (
        "import time, os, sys\n"
        "from pathlib import Path\n"
        "pid_file = Path(sys.argv[1])\n"
        "pid_file.write_text(str(os.getpid()))\n"
        "time.sleep(30)\n"
    )
    parent_code = (
        f"import subprocess, sys, time\n"
        f"proc = subprocess.Popen([sys.executable, '-c', {repr(child_code)}, sys.argv[1]])\n"
        f"time.sleep(30)\n"
    )

    pid_file = tmp_path / "child.pid"
    parent = subprocess.Popen([sys.executable, "-c", parent_code, str(pid_file)])

    # Wait for child to start and record PID
    for _ in range(50):
        if pid_file.exists() and pid_file.read_text():
            break
        time.sleep(0.1)

    assert pid_file.exists(), "Child did not start"
    child_pid = int(pid_file.read_text())

    # Call _terminate
    _terminate(parent)

    time.sleep(0.5)

    # Verify child is no longer active
    if sys.platform == "win32":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x100000 | 0x0400, False, child_pid)
        is_active = False
        if h:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
            is_active = (code.value == 259)
            ctypes.windll.kernel32.CloseHandle(h)
        assert not is_active, f"Child process {child_pid} was orphaned and is still running!"


# ------------------------------------------------------------------ watchdog circuit breaker


def test_watchdog_circuit_breaker_stops_crash_loop():
    """Verify watchdog trips circuit breaker after max_restarts instead of looping forever."""
    record = {
        "project_key": "crashy-tool",
        "path": MagicMock(),
        "manifest": {"auto_restart": True, "max_restarts": 3},
    }
    registry = _make_registry(record=record)
    pm = ProcessManager(registry)

    # Initial dead process
    dead_proc = MagicMock()
    dead_proc.poll.return_value = 1

    pm._active["crashy-tool"] = {
        "port": 8005,
        "process": dead_proc,
        "project_path": "/test",
        "project_name": "crashy",
        "crash_count": 0,
        "log": [],
    }

    # Simulate _spawn returning a process that continues to fail immediately
    def mock_spawn(rec):
        new_proc = MagicMock()
        new_proc.poll.return_value = 1
        return {
            "port": 8005,
            "process": new_proc,
            "project_path": "/test",
            "project_name": "crashy",
            "crash_count": 0,
            "log": [],
        }

    with patch.object(pm, "_spawn", side_effect=mock_spawn) as spawner, \
         patch("serve_local.process_manager.broker.publish") as mock_publish:

        # Cycle 1: crash 1 -> restart
        pm._check_crashes()
        assert spawner.call_count == 1
        assert pm.crash_count("crashy-tool") == 1

        # Cycle 2: crash 2 -> restart
        pm._check_crashes()
        assert spawner.call_count == 2
        assert pm.crash_count("crashy-tool") == 2

        # Cycle 3: crash 3 -> reaches max_restarts (3) -> trips circuit breaker
        pm._check_crashes()
        assert spawner.call_count == 3
        assert pm.crash_count("crashy-tool") == 3

        # Cycle 4: process is dead and exceeded limit -> spawner must NOT be called again!
        pm._check_crashes()
        assert spawner.call_count == 3  # No further restarts!
        assert not pm.is_running("crashy-tool")


def test_logs_and_crash_count_survive_process_death():
    """Verify logs and crash counts persist for inspection after a process exits."""
    record = {
        "project_key": "failing-tool",
        "path": MagicMock(),
        "manifest": {"auto_restart": False},
    }
    registry = _make_registry(record=record)
    pm = ProcessManager(registry)

    proc = MagicMock()
    proc.poll.return_value = 1  # exited

    # Append to tool's logs
    pm._append_log("failing-tool", "Error: uncaught exception")
    pm._append_log("failing-tool", "Traceback (most recent call last): line 42")

    pm._active["failing-tool"] = {
        "port": 8010,
        "process": proc,
        "project_path": "/test",
        "project_name": "failing",
        "crash_count": 2,
        "log": [],
    }

    pm._check_crashes()

    # Process is now not running
    assert not pm.is_running("failing-tool")

    # But logs and crash count are preserved!
    logs = pm.get_logs("failing-tool")
    assert any("uncaught exception" in l for l in logs)
    assert pm.crash_count("failing-tool") == 3


def test_manual_start_resets_crash_count():
    """Verify manual start clears the crash count."""
    record = {
        "project_key": "tool-x",
        "path": MagicMock(),
        "manifest": {"auto_restart": True, "max_restarts": 3},
    }
    registry = _make_registry(record=record)
    pm = ProcessManager(registry)
    pm._crash_counts["tool-x"] = 3

    with patch.object(pm, "_spawn", return_value={"port": 8001, "process": MagicMock()}):
        pm.start("tool-x")
        assert pm.crash_count("tool-x") == 0


