"""Compatibility entry point for the local desk. See tools.trading_world.player."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.trading_world import player as _desk
from tools.trading_world.player import main


def __getattr__(name):
    return getattr(_desk, name)


if __name__ == "__main__":
    main()
