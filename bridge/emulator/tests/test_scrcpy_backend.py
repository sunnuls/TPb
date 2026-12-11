"""Capture lifecycle regressions; no real ADB commands."""
from unittest.mock import Mock, patch

import numpy as np
import pytest

from bridge.emulator.scrcpy_backend import ScrcpyBackend


def test_stopped_backend_never_restarts():
    backend = ScrcpyBackend("test", frame_timeout=0)
    with patch.object(backend, "restart") as restart:
        for _ in range(6):
            assert backend.get_frame() is None
        restart.assert_not_called()


def test_three_missing_frames_restart():
    backend = ScrcpyBackend("test", frame_timeout=0)
    backend._enabled = backend._started = True
    with patch.object(backend, "restart") as restart:
        assert backend.get_frame() is None
        assert backend.get_frame() is None
        restart.assert_not_called()
        assert backend.get_frame() is None
        restart.assert_called_once()


def test_bgr_and_conversion_failures():
    backend = ScrcpyBackend("test", frame_timeout=0)
    backend._enabled = backend._started = True
    frame = Mock()
    frame.to_ndarray.return_value = np.zeros((2, 3, 3), dtype=np.uint8)
    backend._latest = frame
    backend._latest_seq = 1
    assert backend.get_frame().shape == (2, 3, 3)
    frame.to_ndarray.assert_called_once_with(format="bgr24")
    frame.to_ndarray.side_effect = ValueError("corrupt")
    with patch.object(backend, "restart") as restart:
        for _ in range(3):
            backend._latest_seq += 1
            assert backend.get_frame() is None
        restart.assert_called_once()


def test_launch_failure_releases_forward():
    backend = ScrcpyBackend("test", server_version="4.1")
    with patch("bridge.emulator.scrcpy_backend.av", Mock()), \
         patch.object(backend, "_find_server", return_value="server"), \
         patch.object(backend, "_adb") as adb, \
         patch("bridge.emulator.scrcpy_backend.subprocess.Popen", side_effect=OSError("failed")):
        with pytest.raises(OSError):
            backend.start()
        adb.assert_any_call("forward", "--remove", "tcp:8000", timeout=5)
        assert not backend._started


def test_stop_only_removes_owned_forward():
    backend = ScrcpyBackend("test")
    with patch.object(backend, "_adb") as adb:
        backend.stop()
        adb.assert_not_called()
        backend._forwarded = True
        backend.stop()
        backend.stop()
        adb.assert_called_once_with("forward", "--remove", "tcp:8000", timeout=5)
