"""Synthetic checks for personal clocks, matched orders and return timing."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

if __package__:
    from . import dividend_reentry as r, dividend_reentry_branches as b
    from .dividend_liquidity import EVENT
    from .dividend_reentry_windows import opportunities, rights
else:
    import dividend_reentry as r
    import dividend_reentry_branches as b
    from dividend_liquidity import EVENT
    from dividend_reentry_windows import opportunities, rights


class ReentryTests(unittest.TestCase):
    def test_open_clock_and_preceding_center(self):
        self.assertEqual(r.later(959, 1), 1200)
        self.assertEqual(r.later(40459, 125), 40824)
        with self.assertRaises(ValueError):
            r.clock(960)
        p = [SimpleNamespace(side=d, high=h, low=l) for d, h, l in
             [(1, 2803, 2790), (-1, 2755, 2751), (1, 2766, 2760), (-1, 2742, 2741)]]
        self.assertEqual(r.core(p), (2751, 2766))
        with self.assertRaises(ValueError):
            r.core(p[::-1])

    def test_contact_follows_actual_peak_not_earlier_low_and_gap(self):
        tape = np.zeros(5, dtype=EVENT)
        tape["tick"] = [10, 12, 12, 22, 25]
        tape["price"] = [99, 110, 104, 90, 101]
        data = SimpleNamespace(leg=lambda left, right: (tape, []))
        x = np.zeros((37, 4), int)
        ticks = np.arange(4, 185, 5)
        x[:, 3] = 106
        x[4, 3] = 90
        a = dict(extreme=14, observed=19, lo=100, hi=102, new=110, two_tick=12, close=106)
        r.contact(data, a, x, ticks)
        self.assertEqual((a["touch"], a["inside"], a["close_time"]), (22, 25, 24))
        self.assertEqual(a["gap40"], 4)
        tape["price"][2] = 102
        r.contact(data, a, x, ticks)
        self.assertEqual(a["touch"], 12)

    def test_replacements_and_maker_direction(self):
        tape = np.zeros(2, dtype=EVENT)
        tape["tick"] = [0, 1]
        tape["actor"] = [1, 1]
        tape["signed"] = [7, -4]
        data = SimpleNamespace(leg=lambda l, h: (tape, np.array([0, 0])),
                               lut=np.array([[0, 1], [2, 1]]))
        legs = r.participants(data, -1, 1)
        np.testing.assert_array_equal(r.net(legs, 3), [7, -3, -4])
        self.assertEqual(r.first_time(tape["tick"], tape["signed"] > 0), 0)
        self.assertIsNone(r.first_time(tape["tick"], tape["signed"] == 5))

    def test_issuance_is_inventory_only(self):
        tape = np.zeros(2, dtype=EVENT)
        tape["tick"] = [0, 3]
        tape["actor"] = [1, 1]
        tape["signed"] = [4, -3]
        data = SimpleNamespace(events=tape, times=tape["tick"], hits=np.arange(2),
                               makers=np.array([0, 0]))
        accounts = [dict(id=0, opening_shares=[1], closing_shares=[7],
                         outside=dict(issues=[dict(stock=0, qty=5, tick=2)])),
                    dict(id=1, opening_shares=[4], closing_shares=[3])]
        held = r.holdings(data, accounts, 0, [0, 2, 3])
        for t, q in [(0, [5, 0]), (2, [10, 0]), (3, [7, 3])]:
            np.testing.assert_array_equal(held[t], q)

    def test_changing_positions_are_clipped_per_person_after_both_sides(self):
        rng = np.random.default_rng(140)
        for n in (0, 1, 13, 72, 240):
            buyer = rng.integers(0, 6, n)
            seller = (buyer + rng.integers(1, 6, n)) % 6
            qty = rng.integers(1, 19, n)
            for sold in (np.zeros(6, int), np.array([1, 3, 0, 40, 0, 12])):
                observed = r.restored_path(buyer, seller, qty, sold)
                expected, net = [], np.zeros(6, int)
                for i, j, q in zip(buyer, seller, qty):
                    net[i] += q
                    net[j] -= q
                    expected.append(np.clip(net, 0, sold).sum())
                np.testing.assert_array_equal(observed, expected)

    def test_same_tick_sequence_and_landmark(self):
        rows = [dict(rot=dict(sold=s, give40=z), cut=44, touch=t) for s, z, t in
                [(4, 0, 20), (8, 4, 44), (3, 1, 45), (4, 2, None)]]
        self.assertEqual(r.split(r.groups(rows)), {"below": [1, 1], "reached": [0, 1]})
        self.assertEqual(r.split(rows, threshold=4), {"below": [1, 1], "reached": [2, 3]})
        buyer = np.array([0, 2, 1])
        seller = np.array([2, 0, 2])
        path = r.restored_path(buyer, seller, np.array([8, 5, 2]), np.array([6, 4, 0]))
        np.testing.assert_array_equal(path, [6, 3, 5])

    def test_rights_on_swap_tick_income_excludes_tick_zero(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder)
            (src / "rights.json").write_text(json.dumps(dict(initial=[1, 0], swaps=[[2, 0, 0, 1]])))
            data = [dict(rights_open=1, rights_close=0, eligible_ticks=[1, 0, 0, 0, 0]),
                    dict(rights_open=0, rights_close=1, eligible_ticks=[2, 0, 0, 0, 0])]
            np.testing.assert_array_equal(rights(src, data, 4), [[1, 1, 0, 0], [0, 0, 1, 1]])

    def test_old_fills_during_rest_and_active_window_are_separate(self):
        live = np.zeros((4, 6), bool)
        live[2, -1] = True
        schedule = live.copy()
        schedule[1, 2] = True
        lut = np.tile(np.arange(4), (6, 1))
        ids = np.arange(4)
        mask = np.ones(4, bool)
        values = np.array([0, 0, 0, 2])
        result = opportunities(dict(stock="S1", observed=0, cut=5), mask, ids,
                               (live, schedule), np.ones((4, 6), int), lut,
                               np.full(4, 3), values, np.array([0, 0, 1, 0]), values, values)
        self.assertEqual((result["absent"], result["absent_no_buy"], result["present_no_buy"]),
                         (3, 2, 1))
        self.assertEqual((result["off_clock_no_buy"], result["frozen_no_buy"],
                          result["had_time_no_fills"]), (1, 1, 1))

    def test_filter_is_only_for_the_original_occupant_and_side(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            (p / "accounts.jsonl").write_text('{"group":"carry"}\n')
            specs = [dict(tick=t, account=0, group=g, generation=i+1, kind="entry")
                     for i, (t, g) in enumerate([(3, "rotation"), (6, "flow")])]
            (p / "roster.json").write_text(json.dumps(specs, separators=(",", ":")))
            upper = b.generation_bounds(p, {0: 1}, 4, 8)
            with self.assertRaises(ValueError):
                b.generation_bounds(p, {0: 0}, 4, 8)
        self.assertEqual(upper, {0: 6})
        fill = dict(tick=5, account=1, kind="hit", maker=0, price=110, qty=2,
                    phase="trading", side="Buy")
        # Old resting bid is allowed to fill. The new occupant can initiate a buy.
        buy = dict(fill, account=0, maker=1, side="Sell")
        self.assertEqual(list(b.branch_fills([fill, dict(buy, tick=6)], 4, upper, "no-buy", 5)),
                         [(5, 110, 0, 1, 2), (6, 110, 0, 1, 2)])
        with self.assertRaises(ValueError):
            list(b.branch_fills([buy], 4, upper, "no-buy", 5))

    def test_touch_close_last_trade_and_censoring(self):
        row = dict(observed=954, end=1214, hi=101, lo=98)
        values = [(955, 105, 0, 1, 2), (1200, 96, 1, 0, 4), (1204, 104, 1, 0, 6),
                  (1208, 100, 1, 0, 6)]
        out = b.outcome(values, row, {0: 1203})
        self.assertEqual((out["touch"], out["delay"], out["inside"], out["close_time"]),
                         (1200, 6, 1208, 1209))
        self.assertEqual((out["buy"], out["sell"]), (2, 4))
        self.assertEqual([b.effect(i, j) for i, j in
                          ((None, None), (None, 2), (1, None), (2, 1), (2, 2), (2, 3))],
                         ["unreached", "new", "avoided", "earlier", "same", "later"])

    def test_saved_evidence_reconciles_with_the_summary(self):
        base = Path(__file__).resolve().parents[1] / "docs/dividend-lab/reentry"

        def table(name):
            with (base / name).open(encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f))

        report = r.read(base / "summary.json")
        tops = table("tops.csv")
        self.assertEqual(len(tops), report["centers"])
        for tag, result in (("rot", "rotation"), ("rot_flat", "full_exit"),
                            ("empty", "also_empty_at_confirmation")):
            tally = {"below": [0, 0], "reached": [0, 0]}
            for row in tops:
                if not row[tag + "_n"] or (row["touch"] and int(row["touch"]) <= int(row["cut"])):
                    continue
                filled = 2 * int(row[tag + "_give40"]) >= int(row[tag + "_sold"])
                cell = tally["reached" if filled else "below"]
                cell[0] += bool(row["touch"])
                cell[1] += 1
            self.assertEqual(tally, report[result]["primary"])
        pairs = table("paired.csv")
        self.assertEqual(len({a["run"] for a in pairs}), 24)
        for a in pairs:
            for case in ("base", "test"):
                if a[case + "_touch"]:
                    self.assertEqual(r.clock(int(a[case + "_touch"])) - r.clock(int(a["observed"])),
                                     int(a[case + "_delay"]))
        stages = table("s5.csv")
        for path in {a["path"] for a in stages}:
            steps = [a for a in stages if a["path"] == path]
            self.assertEqual(len(steps), 3)
            which = "S5-511224-funds-no-sell" if path == "base" else path
            row = next(x for x in pairs if x["run"] == which)
            pref = "base" if path == "base" else "test"
            self.assertEqual(min(int(a["low"]) for a in steps), int(row[pref + "_low"]))
            self.assertEqual(steps[-1]["final"], row[pref + "_last"])
            self.assertEqual(sum(int(a["classic_trail"]) for a in steps),
                             sum(int(a[k]) for a in steps for k in ("turtle_trail", "sma_trail")))


if __name__ == "__main__":
    unittest.main()
