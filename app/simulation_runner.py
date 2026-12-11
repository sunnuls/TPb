"""Bounded local training sessions with durable coordination evidence."""
from __future__ import annotations

from collections import deque
from copy import deepcopy
import json
from pathlib import Path
import threading
import time
from uuid import uuid4

from sim_engine.local_coordination import LocalTable


class SimulationRunner:
    def __init__(self, directory: Path | None = None):
        self.directory = directory or Path(__file__).resolve().parents[1] / "runs" / "local_simulation"
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread = None
        self._table = None
        self._events = deque(maxlen=150)
        self._state = "stopped"
        self._error = ""
        self._log = None
        self._session = ""
        self._seq = 0

    def start(self, seed: int = 42, hands: int = 10, interval: float = 1.0) -> dict:
        if type(seed) is not int or type(hands) is not int or not 1 <= hands <= 50:
            raise ValueError("Seed must be an integer; hands must be 1..50")
        if not 0.01 <= interval <= 5:
            raise ValueError("Interval must be 0.01..5 seconds")
        self.stop()
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._session = uuid4().hex
            self._log = self.directory / f"{self._session}.jsonl"
            self._table = LocalTable(seed)
            self._events.clear()
            self._seq = 0
            self._error = ""
            self._stop.clear()
            self._state = "running"
            self._record({"event": "SESSION_STARTED", "seed": seed, "hands": hands,
                          "mode": "local_simulation"})
            self._thread = threading.Thread(target=self._run, args=(hands, interval), daemon=True,
                                            name="local-poker-simulation")
            self._thread.start()
            return {"ok": True, "session": self._session}

    def _record(self, event: dict):
        self._seq += 1
        event = {"seq": self._seq, "time": time.time(), "session": self._session, **event}
        with self._log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        self._events.append(event)

    def _run(self, hands: int, interval: float):
        try:
            while not self._stop.is_set():
                with self._lock:
                    for event in self._table.step():
                        self._record(event)
                    if self._table.finished and self._table.hand >= hands:
                        self._record({"event": "SESSION_COMPLETED", "hands": hands})
                        self._state = "completed"
                        return
                if self._stop.wait(interval):
                    break
            with self._lock:
                self._record({"event": "SESSION_STOPPED"})
                self._state = "stopped"
        except Exception as exc:
            with self._lock:
                self._state = "error"
                self._error = str(exc)

    def stop(self) -> dict:
        self._stop.set()
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
            if thread.is_alive():
                raise RuntimeError("Simulation worker did not stop")
        self._thread = None
        return {"ok": True}

    def status(self) -> dict:
        with self._lock:
            return deepcopy({"state": self._state, "error": self._error,
                             "session": self._session, "log_path": str(self._log or ""),
                             "events": list(self._events),
                             "table": self._table.snapshot() if self._table else None})


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the local coordination simulator without phones or UI")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--hands", type=int, default=3)
    parser.add_argument("--interval", type=float, default=0.01)
    args = parser.parse_args()
    runner = SimulationRunner()
    try:
        runner.start(args.seed, args.hands, args.interval)
        runner._thread.join(timeout=60)
        result = runner.status()
        print(json.dumps({key: value for key, value in result.items() if key != "events"}, ensure_ascii=True, indent=2))
        raise SystemExit(0 if result["state"] == "completed" else 1)
    finally:
        runner.stop()
