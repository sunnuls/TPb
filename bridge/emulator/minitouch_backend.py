"""Minitouch input backend for real Android devices.

Talks to the ``minitouch`` binary (https://github.com/DeviceFarmer/minitouch) that
must already be pushed to ``/data/local/tmp/minitouch`` on the device::

    adb -s <serial> push minitouch /data/local/tmp/ && adb -s <serial> shell chmod +x /data/local/tmp/minitouch

Flow: ``adb forward tcp:<port> localabstract:minitouch`` -> start the binary in the
background -> connect a TCP socket -> send ``d/m/u/c`` protocol lines.

Coordinates are in minitouch's own touch space (``max_x`` / ``max_y`` from the
protocol header, see :attr:`MinitouchBackend.max_x`); on most devices that equals the
screen resolution in the current rotation.
"""

from __future__ import annotations

import logging
import random
import socket
import subprocess
import sys
import threading
import time
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

MINITOUCH_PATH = "/data/local/tmp/minitouch"
DEFAULT_PORT = 1111
PRESSURE = 50

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


class MinitouchError(RuntimeError):
    """Raised when minitouch is missing, cannot start, or the connection is lost."""


class MinitouchBackend:
    """Low-level touch injection through minitouch."""

    def __init__(
        self,
        serial: str,
        adb_path: str = "adb",
        port: int = DEFAULT_PORT,
        connect_timeout: float = 5.0,
        max_reconnects: int = 3,
    ) -> None:
        self.serial = serial
        self.adb_path = adb_path
        self.port = port
        self.connect_timeout = connect_timeout
        self.max_reconnects = max_reconnects

        self.max_contacts = 0
        self.max_x = 0
        self.max_y = 0
        self.max_pressure = 0

        self._sock: Optional[socket.socket] = None
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()  # one gesture at a time

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Forward the port, launch minitouch and connect.

        Retries the whole sequence (also after a dropped socket) up to
        ``max_reconnects`` times. Raises :class:`MinitouchError` when the binary is
        absent or all attempts fail.
        """
        with self._lock:
            self._check_binary()  # a missing binary is never retried

            last_exc: Optional[Exception] = None
            for attempt in range(1, self.max_reconnects + 1):
                try:
                    self._teardown()
                    self._kill_remote()  # free the abstract socket from a stale instance
                    self._adb("forward", f"tcp:{self.port}", "localabstract:minitouch")
                    self._launch_process()
                    self._connect()
                    logger.info("minitouch ready on %s (%dx%d, contacts=%d)",
                                self.serial, self.max_x, self.max_y, self.max_contacts)
                    return
                except (OSError, MinitouchError, subprocess.SubprocessError) as exc:
                    last_exc = exc
                    logger.warning("minitouch start attempt %d/%d failed: %s",
                                   attempt, self.max_reconnects, exc)
                    self._teardown()
                    time.sleep(0.5 * attempt)
            raise MinitouchError(f"cannot start minitouch on {self.serial}: {last_exc}")

    def stop(self) -> None:
        """Close the socket, kill the minitouch process and drop the port forward."""
        with self._lock:
            self._teardown()
            self._kill_remote()
            try:
                self._adb("forward", "--remove", f"tcp:{self.port}", timeout=5)
            except (OSError, MinitouchError, subprocess.SubprocessError):
                pass
            logger.info("minitouch stopped on %s", self.serial)

    def is_connected(self) -> bool:
        return (
            self._sock is not None and self._sock.fileno() >= 0
            and self._proc is not None and self._proc.poll() is None
        )

    def __enter__(self) -> "MinitouchBackend":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # ------------------------------------------------------------------ gestures

    def tap(self, x: int, y: int, duration_ms: Optional[int] = None) -> bool:
        """Tap at (x, y) with gaussian coordinate noise (sigma = 2 px).

        ``duration_ms=None`` picks a random press length in 40-120 ms.
        """
        if duration_ms is None:
            duration_ms = random.randint(40, 120)
        x = self._clamp(x + random.gauss(0, 2), self.max_x)
        y = self._clamp(y + random.gauss(0, 2), self.max_y)

        with self._lock:
            ok = self._send(f"d 0 {x} {y} {PRESSURE}\nc\n")
            if not ok:
                return False
            time.sleep(duration_ms / 1000.0)
            return self._send("u 0\nc\n")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        """Swipe from (x1, y1) to (x2, y2) through 5-10 intermediate points."""
        num_points = random.randint(5, 10)
        delay = duration_ms / 1000.0 / num_points
        points = self._interpolate(x1, y1, x2, y2, num_points)

        with self._lock:
            for i, (px, py) in enumerate(points):
                px, py = self._clamp(px, self.max_x), self._clamp(py, self.max_y)
                # first point presses down, the rest move the contact
                cmd = "d" if i == 0 else "m"
                if not self._send(f"{cmd} 0 {px} {py} {PRESSURE}\nc\n"):
                    return False
                time.sleep(delay)
            return self._send("u 0\nc\n")

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _clamp(value: float, upper: int) -> int:
        v = int(round(value))
        if v < 0:
            return 0
        if upper > 0 and v > upper:
            return upper
        return v

    @staticmethod
    def _interpolate(x1: int, y1: int, x2: int, y2: int, n: int) -> List[Tuple[int, int]]:
        if n < 2:
            return [(x2, y2)]
        return [
            (round(x1 + (x2 - x1) * i / (n - 1)), round(y1 + (y2 - y1) * i / (n - 1)))
            for i in range(n)
        ]

    def _adb(self, *args: str, timeout: float = 10.0) -> str:
        cmd = [self.adb_path, "-s", self.serial, *args]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                 creationflags=_CREATE_NO_WINDOW)
        except FileNotFoundError as exc:
            raise MinitouchError(f"adb not found: {self.adb_path}") from exc
        out = res.stdout.decode("utf-8", errors="replace").strip()
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise MinitouchError(f"adb {' '.join(args)} failed: {err or out}")
        return out

    def _check_binary(self) -> None:
        try:
            self._adb("shell", "ls", MINITOUCH_PATH, timeout=8)
        except MinitouchError as exc:
            raise MinitouchError(
                f"{MINITOUCH_PATH} not found on {self.serial}: push the minitouch binary "
                f"and chmod +x it ({exc})"
            ) from exc

    def _launch_process(self) -> None:
        self._proc = subprocess.Popen(
            [self.adb_path, "-s", self.serial, "shell", MINITOUCH_PATH],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )

    def _connect(self) -> None:
        """Connect to the forwarded port (the binary needs a moment to open its socket)."""
        deadline = time.monotonic() + self.connect_timeout
        last_exc: Optional[Exception] = None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                raise MinitouchError(f"minitouch exited with code {self._proc.returncode}")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            try:
                sock.connect(("127.0.0.1", self.port))
                self._read_header(sock)
                sock.settimeout(None)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._sock = sock
                return
            except (OSError, MinitouchError) as exc:
                last_exc = exc
                sock.close()
                time.sleep(0.2)
        raise MinitouchError(f"cannot connect to minitouch on localhost:{self.port}: {last_exc}")

    def _read_header(self, sock: socket.socket) -> None:
        """Parse ``v 1`` / ``^ contacts max_x max_y pressure`` / ``$ pid``."""
        buf = b""
        while b"$" not in buf or not buf.endswith(b"\n"):
            chunk = sock.recv(256)
            if not chunk:
                raise MinitouchError("minitouch closed the connection during handshake")
            buf += chunk
        for line in buf.decode("ascii", errors="replace").splitlines():
            parts = line.split()
            if parts and parts[0] == "^" and len(parts) >= 5:
                self.max_contacts, self.max_x, self.max_y, self.max_pressure = map(int, parts[1:5])
        logger.debug("minitouch header: %r", buf)

    def _send(self, data: str) -> bool:
        """Send protocol text; on a dropped socket reconnect once and resend."""
        if self._sock is None:
            logger.warning("minitouch not connected, reconnecting")
            if not self._reconnect():
                return False
        try:
            self._sock.sendall(data.encode("ascii"))  # type: ignore[union-attr]
            return True
        except OSError as exc:
            logger.warning("minitouch socket lost (%s), reconnecting", exc)
            if not self._reconnect():
                return False
            try:
                self._sock.sendall(data.encode("ascii"))  # type: ignore[union-attr]
                return True
            except OSError as exc2:
                logger.error("minitouch send failed after reconnect: %s", exc2)
                return False

    def _reconnect(self) -> bool:
        try:
            self.start()
            return True
        except MinitouchError as exc:
            logger.error("minitouch reconnect failed: %s", exc)
            return False

    def _kill_remote(self) -> None:
        """Best-effort: killing the local adb process may leave minitouch running on the device."""
        try:
            self._adb("shell", "pkill", "-f", "minitouch", timeout=5)
        except (MinitouchError, subprocess.SubprocessError):
            pass

    def _teardown(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._proc is not None:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2)
            self._proc = None
