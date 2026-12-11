"""
HIVE Launcher entry — opens the Poker Bots window (new UI).

The PyQt Accounts/Live View chrome is no longer started.
Backend modules in launcher/ stay for coordination, seating and collusion.
"""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)

logger = logging.getLogger(__name__)


def main() -> int:
    logger.info("Starting Poker Bots UI (HIVE backend still loaded from launcher/)")
    from app.main import main as app_main

    app_main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
