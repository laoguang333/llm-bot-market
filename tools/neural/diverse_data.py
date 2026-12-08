"""Six signed objective labels. Only use rows passing the v5 session filter."""

import sys
from pathlib import Path

from macd_data import PLAN, export, np


def targets(bars, ix, unit):
    _, h, l, c, _ = bars.T
    now = c[ix]
    future5 = c[ix + 5] - now
    prev5 = now - c[ix - 5]
    window = np.lib.stride_tricks.sliding_window_view
    upper = window(h, 20)[ix - 19].max(1)
    lower = window(l, 20)[ix - 19].min(1)
    mean = window(c, 20)[ix - 19].mean(1)
    # Future magnitude outside the known range, in the sign of the break.
    breakout = (c[ix + 10] - upper).clip(min=0) + (c[ix + 10] - lower).clip(max=0)
    reversal = np.where(future5 * prev5 < 0, future5, 0.0)
    # Signed part of the next move that closes the current gap to the mean.
    gap = mean - now
    revert = np.sign(gap) * np.clip((c[ix + 15] - now) * np.sign(gap), 0, np.abs(gap))
    up = window(h, 30)[ix + 1].max(1) - now
    down = now - window(l, 30)[ix + 1].min(1)
    return (
        np.column_stack(
            [
                (c[ix + 1] - now) / unit,
                (c[ix + 30] - now) / (unit * np.sqrt(30)),
                breakout / (unit * np.sqrt(10)),
                reversal / (unit * np.sqrt(5)),
                revert / (unit * np.sqrt(15)),
                (up - down) / (up + down + unit),
            ]
        )
        .clip(-4, 4)
        .astype("f")
    )


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    folder.mkdir(parents=True)
    for code in PLAN["products"]:
        export(folder, code, extra_targets=targets)
