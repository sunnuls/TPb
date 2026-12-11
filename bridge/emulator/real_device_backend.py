"""CaptureBackend implementation combining scrcpy video and minitouch input.

ADBBackend supplies the CaptureBackend contract, ADB helpers and existing safety
checks. Construction attempts to connect; an offline device remains safe to use.
Call start() to retry and stop() to release both transports explicitly.
"""
import logging
import random
import shlex
import threading
from typing import Optional

import numpy as np

from bridge.emulator.adb_backend import ADBBackend
from bridge.emulator.capture_backend import BackendResolution
from bridge.emulator.minitouch_backend import MinitouchBackend
from bridge.emulator.scrcpy_backend import ScrcpyBackend

logger = logging.getLogger(__name__)


class RealDeviceBackend(ADBBackend):
    def __init__(self, serial: str, adb_path: str = "adb", **capture_options):
        super().__init__(serial=serial, adb_path=adb_path)
        self._lock = threading.RLock()
        self._stopped = threading.Event()
        self._started = False
        self._resources_open = False
        self._capture = ScrcpyBackend(serial, adb_path=adb_path, **capture_options)
        self._touch = MinitouchBackend(serial, adb_path=adb_path)
        self.start()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._stopped.clear()
            self._resources_open = True
            try:
                self._capture.start()
                self._touch.start()
                self._started = True
            except Exception:
                logger.exception("Cannot connect real device %s", self.serial)
                self.stop()

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            self._started = False
            self._last_resolution = None
            if not self._resources_open:
                return
            self._resources_open = False
            for backend in (self._touch, self._capture):
                try:
                    backend.stop()
                except Exception:
                    logger.exception("Failed to close transport on %s", self.serial)

    def is_connected(self) -> bool:
        return self._started and self._capture.is_running() and self._touch.is_connected()

    def capture(self) -> Optional[np.ndarray]:
        with self._lock:
            if not self._started:
                return None
            frame = self._capture.get_frame()
            if frame is not None:
                self._last_resolution = BackendResolution(frame.shape[1], frame.shape[0])
            return frame

    def get_resolution(self) -> Optional[BackendResolution]:
        # A decoded frame reflects any scrcpy scaling and rotation.
        return self._last_resolution or super().get_resolution()

    def click(self, x: int, y: int) -> bool:
        with self._lock:
            if self._stopped.is_set() or not self.is_connected() or not self._check_unsafe("click"):
                return False
            return self._touch.tap(x, y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        with self._lock:
            if self._stopped.is_set() or not self.is_connected() or not self._check_unsafe("swipe"):
                return False
            return self._touch.swipe(x1, y1, x2, y2, duration_ms)

    def type_text(self, text: str) -> bool:
        # Minitouch has no keyboard layout API. Use Android's text injection,
        # one character per command, quoting for the remote shell as well.
        # Stock `input text` cannot reliably inject arbitrary Unicode.
        if any(ord(char) < 32 or ord(char) > 126 for char in text):
            logger.warning("ADB text input supports printable ASCII only")
            return False
        with self._lock:
            for index, char in enumerate(text):
                if self._stopped.is_set() or not self.is_connected() or not self._check_unsafe("type_text"):
                    return False
                if index and self._stopped.wait(random.uniform(0.05, 0.15)):
                    return False
                escaped = shlex.quote("%s" if char == " " else char)
                if self._adb_shell(["input", "text", escaped]) is None:
                    return False
            return not self._stopped.is_set()

    def key_event(self, key: str) -> bool:
        with self._lock:
            if self._stopped.is_set() or not self.is_connected():
                return False
            return super().key_event(shlex.quote(key))

    def get_frame(self):
        return self.capture()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()
