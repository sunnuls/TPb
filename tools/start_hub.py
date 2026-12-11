"""
CentralHub launcher for HIVE multi-bot coordination.

Usage:
    python tools/start_hub.py                    # default ws://localhost:8765
    python tools/start_hub.py --port 9000        # custom port
    python tools/start_hub.py --host 0.0.0.0     # bind to all interfaces

Keep this running while bots are playing.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sim_engine.central_hub import CentralHub


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="localhost", help="Host to bind (default: localhost)")
    p.add_argument("--port", type=int, default=8765, help="WebSocket port (default: 8765)")
    p.add_argument("--key", default="", help="Pre-shared Fernet key (base64). Auto-generated if empty.")
    return p.parse_args(argv)


async def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    key = args.key.encode() if args.key else None

    hub = CentralHub(
        host=args.host,
        port=args.port,
        encryption_key=key,
        heartbeat_interval=30.0,
        heartbeat_timeout=90.0,
    )

    print("=" * 60)
    print("HIVE CentralHub")
    print("=" * 60)
    print(f"  listening on ws://{args.host}:{args.port}")
    print(f"  encryption: {'pre-shared' if key else 'auto-generated'}")
    print(f"  heartbeat:  {hub.heartbeat_interval}s / timeout {hub.heartbeat_timeout}s")
    print("=" * 60)
    print("waiting for bots to connect (send register message)...")
    print("press Ctrl+C to stop")
    print()

    await hub.start()

    # periodic status print
    async def status_loop() -> None:
        while True:
            await asyncio.sleep(15)
            envs = {eid: len(aids) for eid, aids in hub.environments.items()}
            print(
                f"[HUB] agents={len(hub.agents)}  "
                f"environments={envs}  "
                f"sessions={len(hub._sessions)}",
                flush=True,
            )

    asyncio.create_task(status_loop())
    await asyncio.Future()  # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[HUB] stopped")
