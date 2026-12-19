"""Local tools for the four-clock futures world."""

import argparse
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=["play", "check", "bench", "behavior"],
        help="play opens the local desk, check validates the world, bench compares release binaries, behavior runs the operator study",
    )
    args = parser.parse_args(sys.argv[1:2])
    if args.command == "play":
        from .player import main as run
    elif args.command == "behavior":
        from .behavior import main as run
    elif args.command == "check":
        from .check import main as run
    else:
        from .bench import main as run

    run(sys.argv[2:])


if __name__ == "__main__":
    main()
