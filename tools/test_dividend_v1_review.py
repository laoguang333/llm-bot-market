import unittest

import numpy as np
from dividend_v1_review import (
    GROUPS,
    HORIZONS,
    forward_moves,
    inventory_pnl,
    net_shares,
)


class ReviewTests(unittest.TestCase):
    def test_split_shared_slot_and_check_counterparties(self):
        bar = {"net_slots": [0] * 6 + [5, -4], "net_oracle": -2, "net_chart": 1}
        flow = {"maker_net": 7}
        net = dict(zip(GROUPS, net_shares([bar], [flow])[0], strict=True))
        self.assertEqual((net["maker"], net["spread"]), (7, -2))
        with self.assertRaisesRegex(ValueError, "unbalanced"):
            net_shares([dict(bar, net_chart=0)], [flow])

    def test_round_trip_and_residual_at_terminal_mark(self):
        # Buy 3, sell 2, then carry one share from the last VWAP to the mark.
        net = np.array([[3, -3], [-2, 2], [0, 0]])
        pnl = inventory_pnl(net, np.array([100, 104, 103]), 101)
        np.testing.assert_array_equal(pnl[:, 0], [12, -1, -2])
        np.testing.assert_array_equal(pnl.sum(axis=0), [9, -9])

    def test_same_forward_sample_and_excluded_unwind(self):
        prices = np.arange(126, dtype=float)
        prices[-24:] = 10000
        net = np.full((len(prices), 2), 500)
        net[:2] = [[3, -3], [-1, 1]]
        weights, changes = forward_moves(net, prices)
        np.testing.assert_array_equal(weights, [4, 4])
        for horizon in HORIZONS:
            expected = 2 * (horizon // 5)
            np.testing.assert_array_equal(changes[horizon], [expected, -expected])
