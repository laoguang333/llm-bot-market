"""Compatibility launcher for the trading world checks."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tools.trading_world import test_player


def load_tests(loader, tests, pattern):
    return loader.loadTestsFromModule(test_player)


if __name__ == "__main__":
    unittest.main(module=test_player)
