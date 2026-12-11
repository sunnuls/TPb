"""Low-latency frame source for real Android devices (scrcpy-server + PyAV).

Push the matching ``scrcpy-server`` to the phone and start it with
disabled stream metadata (bare Annex-B H.264, no control channel), read it
through an ``adb forward`` socket and decode in-process with PyAV. The decoder runs in a
background thread and only the newest frame is kept; BGR conversion happens lazily in
:meth:`ScrcpyBackend.get_frame`, so idle CPU stays low.

Requirements: ``pip install av`` and a scrcpy install (``scrcpy-server`` file next to
``scrcpy`` on PATH, or set ``SCRCPY_SERVER`` / pass ``server_path``).
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

try:  # PyAV is optional at import time so the rest of the package keeps working
    import av
except ImportError:  # pragma: no cover
    av = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

DEVICE_SERVER_PATH = "/data/local/tmp/scrcpy-server.jar"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
_ROOT = Path(__file__).resolve().parents[2]


class ScrcpyError(RuntimeError):
    """Raised when the scrcpy server cannot be found, pushed or started."""


def _parse_bit_rate(value) -> int:
    """'2M' -> 2_000_000, '800K' -> 800_000, 1500000 -> 1500000."""
    if isinstance(value, (int, float)):
        return int(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KkMm]?)\s*", str(value))
    if not m:
        raise ValueError(f"bad bit rate: {value!r}")
    mult = {"": 1, "k": 1_000, "m": 1_000_000}[m.group(2).lower()]
    return int(float(m.group(1)) * mult)


class ScrcpyBackend:
    """Streams the device screen and returns the newest frame as a BGR ndarray."""

    MAX_EMPTY_FRAMES = 3  # consecutive None from get_frame before auto-restart

    def __init__(
        self,
        serial: str,
        adb_path: str = "adb",
        max_fps: int = 15,
        bit_rate: str = "2M",
        port: int = 8000,
        max_size: int = 0,
        server_path: Optional[str] = None,
        server_version: Optional[str] = None,
        frame_timeout: float = 2.0,
    ) -> None:
        if not serial.strip() or max_fps <= 0 or _parse_bit_rate(bit_rate) <= 0:
            raise ValueError("serial, max_fps and bit_rate must be nonempty/positive")
        if not 1 <= port <= 65535 or frame_timeout < 0 or max_size < 0:
            raise ValueError("invalid port, frame_timeout or max_size")
        self.serial = serial
        self.adb_path = adb_path
        self.max_fps = max_fps
        self.bit_rate = bit_rate
        self.port = port
        self.max_size = max_size  # 0 = native resolution
        self.server_path = server_path
        self.server_version = server_version
        self.frame_timeout = frame_timeout

        self._proc: Optional[subprocess.Popen] = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._cond = threading.Condition()
        self._latest = None          # newest av.VideoFrame
        self._latest_seq = 0
        self._consumed_seq = 0
        self._empty_streak = 0
        self._lifecycle = threading.RLock()
        self._started = False
        self._enabled = False
        self._forwarded = False

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Push the server, forward the port, launch scrcpy and begin decoding."""
        if av is None:
            raise ScrcpyError("PyAV is required: pip install av")
        with self._lifecycle:
            if self._started:
                return
            server = self._find_server()
            version = self.server_version or self._detect_version()
            orientation = (
                "capture_orientation=@" if int(version.split('.')[0]) >= 3
                else "lock_video_orientation=-2"
            )
            self._adb("push", str(server), DEVICE_SERVER_PATH)
            self._adb("forward", "--no-rebind", f"tcp:{self.port}", "localabstract:scrcpy")
            self._forwarded = True

            cmd = [
                self.adb_path, "-s", self.serial, "shell",
                f"CLASSPATH={DEVICE_SERVER_PATH}", "app_process", "/", "com.genymobile.scrcpy.Server", version,
                "log_level=warn", "tunnel_forward=true",
                "video=true", "audio=false", "control=false",
                "send_device_meta=false", "send_frame_meta=false",
                "send_dummy_byte=false", "send_stream_meta=false", "cleanup=false",
                orientation,
                f"max_fps={self.max_fps}", f"video_bit_rate={_parse_bit_rate(self.bit_rate)}",
                f"max_size={self.max_size}",
                "video_codec=h264",
            ]
            self._stop_evt.clear()
            try:
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=_CREATE_NO_WINDOW,
                )
                self._sock = self._connect()
            except Exception:
                self._shutdown()
                raise
            self._latest = None
            self._latest_seq = self._consumed_seq = 0
            self._empty_streak = 0
            self._thread = threading.Thread(target=self._reader, name=f"scrcpy-{self.serial}", daemon=True)
            self._thread.start()
            self._started = True
            self._enabled = True
            logger.info("scrcpy started on %s (%d fps, %s)", self.serial, self.max_fps, self.bit_rate)

    def stop(self) -> None:
        """Stop decoding, kill the server and release the forwarded port."""
        with self._lifecycle:
            self._enabled = False
            self._shutdown()
            logger.info("scrcpy stopped on %s", self.serial)

    def restart(self) -> None:
        logger.warning("restarting scrcpy capture on %s", self.serial)
        with self._lifecycle:
            self._shutdown()
            time.sleep(0.5)
            self.start()

    def is_running(self) -> bool:
        return self._started and self._thread is not None and self._thread.is_alive()

    def __enter__(self) -> "ScrcpyBackend":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # ------------------------------------------------------------------ frames

    def get_frame(self, timeout: Optional[float] = None) -> Optional[np.ndarray]:
        """Return the next new frame (BGR) or ``None`` if none arrived within ``timeout``.

        After ``MAX_EMPTY_FRAMES`` consecutive ``None`` results the capture process is
        restarted automatically.
        """
        timeout = self.frame_timeout if timeout is None else timeout
        if not self._enabled:
            return None
        frame = None
        if self._started:
            with self._cond:
                self._cond.wait_for(
                    lambda: self._latest_seq > self._consumed_seq or self._stop_evt.is_set(),
                    timeout=timeout,
                )
                if self._latest_seq > self._consumed_seq and self._latest is not None:
                    frame = self._latest
                    self._consumed_seq = self._latest_seq

        if frame is not None:
            try:
                result = frame.to_ndarray(format="bgr24")
                self._empty_streak = 0
                return result
            except Exception as exc:  # corrupt frame
                logger.debug("frame conversion failed: %s", exc)

        self._empty_streak += 1
        if self._empty_streak >= self.MAX_EMPTY_FRAMES:
            self._empty_streak = 0
            try:
                with self._lifecycle:
                    if self._enabled:
                        self.restart()
            except (ScrcpyError, OSError, subprocess.SubprocessError) as exc:
                logger.error("scrcpy restart failed: %s", exc)
        return None

    # ------------------------------------------------------------------ internals

    def _reader(self) -> None:
        sock = self._sock
        codec = av.CodecContext.create("h264", "r")
        codec.thread_type = "SLICE"
        try:
            while not self._stop_evt.is_set():
                try:
                    data = sock.recv(65536)  # type: ignore[union-attr]
                except socket.timeout:
                    continue  # static screens need not produce new video packets
                if not data:
                    logger.warning("scrcpy stream closed on %s", self.serial)
                    break
                try:
                    for packet in codec.parse(data):
                        for frame in codec.decode(packet):
                            with self._cond:
                                self._latest = frame
                                self._latest_seq += 1
                                self._cond.notify_all()
                except av.error.InvalidDataError as exc:
                    logger.debug("h264 decode error: %s", exc)
        except OSError as exc:
            if not self._stop_evt.is_set():
                logger.warning("scrcpy socket error on %s: %s", self.serial, exc)
        finally:
            with self._cond:
                self._cond.notify_all()

    def _connect(self) -> socket.socket:
        deadline = time.monotonic() + 8.0
        last: Optional[Exception] = None
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                out = self._proc.stdout.read().decode("utf-8", errors="replace") if self._proc.stdout else ""
                raise ScrcpyError(f"scrcpy server exited ({self._proc.returncode}): {out.strip()[-500:]}")
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(1.0)
            try:
                sock.connect(("127.0.0.1", self.port))
                # the forward accepts even before the server listens; a live server sends
                # video data, so wait for the first bytes to be sure the tunnel is real
                first = sock.recv(1, socket.MSG_PEEK)
                if not first:
                    raise OSError("tunnel closed")
                sock.settimeout(5.0)
                return sock
            except OSError as exc:
                last = exc
                sock.close()
                time.sleep(0.25)
        raise ScrcpyError(f"cannot connect to scrcpy on localhost:{self.port}: {last}")

    def _shutdown(self) -> None:
        self._started = False
        self._stop_evt.set()
        if self._sock is not None:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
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
            if self._proc.stdout:
                self._proc.stdout.close()
            self._proc = None
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._thread = None
        # Closing the stream lets our server exit; never kill other scrcpy sessions.
        if self._forwarded:
            try:
                self._adb("forward", "--remove", f"tcp:{self.port}", timeout=5)
            except (ScrcpyError, OSError, subprocess.SubprocessError):
                pass
            self._forwarded = False
        with self._cond:
            self._latest = None
            self._latest_seq = self._consumed_seq = 0
            self._cond.notify_all()

    def _adb(self, *args: str, timeout: float = 20.0) -> str:
        cmd = [self.adb_path, "-s", self.serial, *args]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=_CREATE_NO_WINDOW)
        except FileNotFoundError as exc:
            raise ScrcpyError(f"adb not found: {self.adb_path}") from exc
        out = res.stdout.decode("utf-8", errors="replace").strip()
        if res.returncode != 0:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise ScrcpyError(f"adb {' '.join(args)} failed: {err or out}")
        return out

    def _find_server(self) -> Path:
        candidates = []
        if self.server_path:
            candidates.append(Path(self.server_path))
        if os.environ.get("SCRCPY_SERVER"):
            candidates.append(Path(os.environ["SCRCPY_SERVER"]))
        scrcpy = shutil.which("scrcpy")
        if scrcpy:
            candidates.append(Path(scrcpy).parent / "scrcpy-server")
        candidates.append(_ROOT / "scripts" / "bin" / "scrcpy-server")
        for c in candidates:
            if c.is_file():
                return c
        raise ScrcpyError("scrcpy-server not found; install scrcpy, set SCRCPY_SERVER or pass server_path")

    @staticmethod
    def _detect_version() -> str:
        """The server refuses to start if its version differs from the argument."""
        scrcpy = shutil.which("scrcpy")
        if scrcpy:
            try:
                out = subprocess.run([scrcpy, "--version"], capture_output=True, timeout=5,
                                     creationflags=_CREATE_NO_WINDOW).stdout.decode("utf-8", "replace")
                m = re.search(r"scrcpy\s+(\d+(?:\.\d+)+)", out)
                if m:
                    return m.group(1)
            except (OSError, subprocess.SubprocessError):
                pass
        raise ScrcpyError("cannot detect scrcpy version; pass server_version, e.g. '4.1'")
