"""Start/stop CentralHub for the Poker Bots window."""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class HiveHub:
    def __init__(self) -> None:
        self.proc: Optional[subprocess.Popen] = None
        self.url = "ws://localhost:8765"

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self) -> None:
        if self.running:
            return
        script = ROOT / "tools" / "start_hub.py"
        if not script.is_file():
            logger.warning("start_hub.py missing: %s", script)
            return
        kwargs = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = NO_WINDOW
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", str(script)],
                cwd=str(ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )
            logger.info("CentralHub pid=%s", self.proc.pid)
        except OSError as exc:
            logger.warning("CentralHub start failed: %s", exc)
            self.proc = None

    def stop(self) -> None:
        if not self.running:
            self.proc = None
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except Exception:
            self.proc.kill()
        self.proc = None
        logger.info("CentralHub stopped")
