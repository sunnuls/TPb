from unittest.mock import Mock, patch

import numpy as np
import pytest

from bridge.emulator.capture_backend import CaptureBackend
from bridge.emulator.real_device_backend import RealDeviceBackend


@pytest.fixture
def device():
    with patch("bridge.emulator.real_device_backend.ScrcpyBackend") as video, \
         patch("bridge.emulator.real_device_backend.MinitouchBackend") as touch:
        backend = RealDeviceBackend("phone")
        backend.safety = Mock()
        backend.safety.is_unsafe_mode.return_value = True
        yield backend, video.return_value, touch.return_value
        backend.stop()


def test_contract_start_and_stop(device):
    backend, video, touch = device
    assert isinstance(backend, CaptureBackend)
    backend.start()
    video.start.assert_called_once()
    touch.start.assert_called_once()
    backend.stop()
    backend.stop()
    video.stop.assert_called_once()
    touch.stop.assert_called_once()
    assert not backend.is_connected()
    assert backend.capture() is None
    assert not backend.click(1, 2)


def test_status_requires_both(device):
    backend, video, touch = device
    video.is_running.return_value = True
    touch.is_connected.return_value = False
    assert not backend.is_connected()
    touch.is_connected.return_value = True
    assert backend.is_connected()
    video.is_running.return_value = False
    assert not backend.is_connected()


def test_capture_resolution_and_gestures(device):
    backend, video, touch = device
    frame = np.zeros((20, 10, 3), dtype=np.uint8)
    video.get_frame.return_value = frame
    assert backend.capture() is frame
    assert backend.get_resolution().as_tuple() == (10, 20)
    backend.click(2, 3)
    touch.tap.assert_called_once_with(2, 3)
    backend.swipe(1, 2, 3, 4, 500)
    touch.swipe.assert_called_once_with(1, 2, 3, 4, 500)


def test_resolution_fallback(device):
    backend, _, _ = device
    with patch.object(backend, "_adb_shell", return_value="Physical size: 1080x2400"):
        assert backend.get_resolution().as_tuple() == (1080, 2400)


def test_text_quoting_and_delays(device):
    backend, _, _ = device
    with patch.object(backend, "_adb_shell", return_value="") as shell, \
         patch.object(backend._stopped, "wait", return_value=False) as wait, \
         patch("bridge.emulator.real_device_backend.random.uniform", return_value=0.1) as rng:
        assert backend.type_text("a ;")
        assert [call.args[0][-1] for call in shell.call_args_list] == ["a", "%s", "';'"]
        assert wait.call_count == 2
        rng.assert_called_with(0.05, 0.15)


def test_safety_and_failed_text(device):
    backend, _, touch = device
    backend.safety.is_unsafe_mode.return_value = False
    assert not backend.click(1, 2)
    assert not backend.type_text("1")
    touch.tap.assert_not_called()
    backend.safety.is_unsafe_mode.return_value = True
    with patch.object(backend, "_adb_shell", return_value=None) as shell:
        assert not backend.type_text("12")
        shell.assert_called_once()


def test_partial_start_failure_cleans_both():
    with patch("bridge.emulator.real_device_backend.ScrcpyBackend") as video, \
         patch("bridge.emulator.real_device_backend.MinitouchBackend") as touch:
        touch.return_value.start.side_effect = OSError("offline")
        backend = RealDeviceBackend("offline")
        assert not backend.is_connected()
        video.return_value.stop.assert_called_once()
        touch.return_value.stop.assert_called_once()


def test_cleanup_continues_after_error(device):
    backend, video, touch = device
    touch.stop.side_effect = OSError("failed")
    backend.stop()
    video.stop.assert_called_once()
