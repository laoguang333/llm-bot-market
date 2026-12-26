import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

if __package__:
    from .dividend_intent import (
        assess, comparisons, direction, intervals, joint, reaction, responses, score, trailing,
    )
else:
    from dividend_intent import (
        assess, comparisons, direction, intervals, joint, reaction, responses, score, trailing,
    )


class ForecastTests(unittest.TestCase):
    def test_audit_uses_named_receipts_and_strictly_future_bars(self):
        names = ["fund_tide", "fund_north", "fund_south"]
        stocks = [f"S{i + 1}" for i in range(5)]
        prices = [100] * 5
        values = [
            {"end": 5*i+4, "close": 100, "net_funds": row}
            for i, row in enumerate([[0, -80, 80]] + [[0, 5, -5]] * 8)
        ]
        docs = {
            "bars": {"stocks": stocks, "width": 5, "bars": [values]*5},
            "sessions": {"period": 1200, "closed": 240, "stocks": stocks,
                         "bars": [[{"close": 100}]]*5},
            "regimes": {"opening": prices},
            "summary": {"seed": 1, "ticks": 45, "funds": {
                "flow_order": names, "exit_open_ticks": 0}},
            "fund_days": {
                k: [[{"buy_qty": b, "sell_qty": v}]*5]
                for k, b, v in zip(names, [0, 40, 80], [0, 80, 40], strict=True)
            },
            "fund_forecasts": {
                "order": names, "stride": 40, "horizon": 40, "delay": 5,
                "samples": {
                    name: [[0, [[0]*5, [1 if i == 0 else 0]*5, [-1 if i == 0 else 0]*5]]]
                    for i, name in enumerate(names)
                },
            },
        }
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            for name, data in docs.items():
                (folder / f"{name}.json").write_text(
                    json.dumps(data, separators=(",", ":")), encoding="utf8")
            result = score(folder, replay=True)
            self.assertEqual(result["desks"][names[0]]["both_signs_correct"], 5)
            self.assertEqual(result["rows"][0][2], [100, 100, 0, 40, -40, 1, -1, 0, 0, 0, 0])
            docs["fund_days"][names[1]][0][0]["sell_qty"] = 0
            (folder / "fund_days.json").write_text(json.dumps(docs["fund_days"]), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "daily net"):
                score(folder)

    def test_omits_current_bar_breaks_and_common_exit(self):
        t = intervals(600000, 600000, 1200, 960, 4800)
        self.assertEqual(t.size, 495 * 23)
        self.assertEqual(t[22], 880)
        self.assertEqual(t[23], 1200)
        self.assertEqual(t[-1], 494 * 1200 + 880)
        f = np.zeros((30, 3, 5), np.int64)
        f[0, 1, 3] = 400
        f[1:9, 1, 3] = 5
        f[9, 1, 3] = -29
        a = responses(f, t[:2])
        self.assertEqual(a[:, 1, 3].tolist(), [40, -29])

    def test_price_benchmark_never_looks_inside_the_current_bar(self):
        t = np.array([0, 40, 80, 1200])
        close = np.full((260, 5), 100)
        close[7, 1] = 98
        close[8, 1] = 110
        close[15, 1] = 99
        close[239, 1] = 110
        sign = trailing(close, t, [100] * 5, 1200)
        self.assertEqual(sign[:, 1].tolist(), [0, -1, 1, 0])

    def test_six_calls_and_three_real_trades_are_separate(self):
        a = np.array([[[40, -41, 39], [40, -40, 50], [100, -40, 60]]])
        v = np.array([[[1, -1, 1]] * 6])
        v[0, 0, 1] = 0
        hit = joint(a, v, np.array([[100, 100, 100]]), np.array([[105, 110, 106]]))
        self.assertEqual(hit["buy"]["windows"], 1)
        self.assertEqual(hit["buy"]["all_six_aligned_move"], 1)
        self.assertEqual(hit["sell"]["windows"], 1)
        self.assertEqual(hit["sell"]["all_six_correct"], 0)
        self.assertEqual(hit["sell"]["aligned_move"], 0)

    def test_confirmed_views_can_precede_both_joining_and_opposing(self):
        a = np.array([[[40, -40, 40, 39, 40], [-40, 40, 40, 40, 40], [120, -40, 40, 40, -40]]])
        v = np.ones_like(a)
        v[:, 1] = 0
        v[0, 0, 1] = v[0, 2, 1] = -1
        v[0, 2, 2] = 0
        x = reaction(v, a, 1)
        self.assertEqual(x["buy"], {"predicted": 3, "material": 2,
                                    "confirmed": 1, "joined": 0, "opposed": 1})
        self.assertEqual(x["sell"]["opposed"], 1)
        v[0, 2, 2] = 1
        self.assertEqual(reaction(v, a, 1)["buy"]["joined"], 1)

    def test_path_comparison_matches_the_target_of_each_call(self):
        actual = np.array([[[40, -41, 0], [-41, 40, 10], [12, 40, -8]]])
        signs = np.sign(actual)
        calls = [signs[:, i] for i in (1, 2, 0, 2, 0, 1)]
        trend = np.ones((1, 3))
        x = comparisons(actual, calls, trend, -actual, np.zeros_like(actual))
        self.assertEqual(x["live"]["balanced"], 1.)
        self.assertEqual(x["previous"]["balanced"], 0.)
        self.assertEqual(x["price"]["balanced"], .5)
        self.assertEqual(x["solo"]["balanced"], .5)
        self.assertEqual(x["solo"]["called"], 0)
        self.assertEqual({r["nonzero"] for r in x.values()}, {16})

    def test_abstention_and_imbalance(self):
        y = np.array([-1, 0, 2, 3, 6])
        same = direction(np.ones(5), y)
        self.assertEqual(same["balanced"], .5)
        self.assertEqual(same["accuracy_called"], .75)
        skip = direction(np.array([0, 1, 0, 0, 0]), y)
        self.assertEqual(skip["called"], 0)
        self.assertEqual(skip["balanced"], .5)
        self.assertIsNone(skip["accuracy_called"])

    def test_opposite_direction_requires_distinct_predictions(self):
        y = np.array([[[2, 1, 0], [3, -7, -1], [-1, 4, -2]]])
        p = np.sign(y)
        a = assess(p, y, 0)
        self.assertEqual(a["opposite"]["nonzero"], 2)
        self.assertEqual(a["opposite"]["balanced"], 1.)
        self.assertEqual(a["both_signs_correct"], 2)
        self.assertEqual(assess(p[:, [0, 2, 1]], y, 0)["opposite"]["balanced"], 0.)
        self.assertEqual(assess(np.ones_like(p), y, 0)["opposite"]["balanced"], .5)


if __name__ == "__main__":
    unittest.main()
