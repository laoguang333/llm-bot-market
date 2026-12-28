"""Validate the published S1 tick tape without replaying the simulation."""

import json
import unittest

import numpy as np


from script import PROJECT_ROOT
from script.dividend.experiment.sell.detail import aggregate


class S1Volume(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = PROJECT_ROOT / "docs/dividend/research/sell"
        data = (folder / "s1-data.js").read_text(encoding="utf-8")
        cls.data = json.loads(data.removeprefix("window.s1Detail=").strip().removesuffix(";"))

    def test_aggregate_counts_both_sides_only_once(self):
        prints = [[1, 2706, -6, 236, 109], [1, 2711, -18, 807, 806], [3, 2732, 4, 804, 33]]
        ticks = aggregate(prints, 1, 3)
        self.assertFalse(ticks[1].any())  # no artificial candle
        bar = aggregate(prints, 1, 1, 3)[0]
        self.assertEqual(bar[:11].tolist(), [2706, 2732, 2706, 2732, 28, 4, 0, 18, -18, 4, 6])
        self.assertEqual(bar[11], 6 * 2706 + 18 * 2711 + 4 * 2732)

    def test_published_tick_bars_match_every_trade(self):
        paths = [(self.data["prefix"], self.data["previous"])]
        paths.extend(
            (self.data[n]["ticks"], self.data[n]["tape"]) for n in ["control", "even", "guarded"]
        )
        for ticks, prints in paths:
            self.assertEqual(len(ticks), len(prints))
            for row, batch in zip(ticks, prints):
                prices = [p[0] for p in batch]
                self.assertEqual(
                    row[:4], [prices[0], max(prices), min(prices), prices[-1]] if prices else [0] * 4
                )
                self.assertEqual(row[4], sum(abs(p[1]) for p in batch))
                self.assertEqual(row[5], sum(-p[1] for p in batch if len(p) > 2))
                self.assertEqual(row[6], sum(p[1] for p in batch if p[1] > 0))
                self.assertEqual(row[7], sum(-p[1] for p in batch if len(p) == 2 and p[1] < 0))

    def test_low_was_not_an_added_seller_print(self):
        e, g = self.data["even"], self.data["guarded"]
        self.assertEqual(e["tape"][:73], g["tape"][:73])
        self.assertEqual(e["tape"][79][4], [2706, -6])
        self.assertEqual(e["tape"][79][-2:], [[2711, -18, 1], [2710, -2, 1]])
        self.assertEqual([x[0] for x in g["bids"] if not x[7]], [74, 79])
        self.assertEqual([sum(t[5] for t in r["ticks"]) for r in (e, g)], [1600, 1565])
        a = np.array(e["ticks"])
        self.assertEqual(a[75:80, 4:].sum(axis=0).tolist(), [345, 100, 130, 115, 115])
        self.assertEqual((a[35:75, 4:8].sum(axis=0) / 8).tolist(), [230.75, 100, 88, 42.75])

    def test_volume_ratios_use_eight_prior_complete_bars(self):
        for name, left, right, ratio in [
            ("even", 75, 80, 1.50),
            ("even", 1325, 1345, 1.51),
            ("control", 1465, 1480, 1.88),
            ("even", 1565, 1600, 0.83),
        ]:
            v = np.array(self.data[name]["ticks"])[:, 4]
            self.assertEqual(round(v[left:right].mean() / v[left - 40 : left].mean(), 2), ratio)


if __name__ == "__main__":
    unittest.main()
