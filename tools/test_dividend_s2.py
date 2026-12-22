"""Lightweight checks on the S2 study and exported results. No markets launched."""

import csv
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from dividend_horizon_diagnostics import package, unpack
from dividend_s2_case import SEED, range_pct, verify_prefix
from dividend_s2_replay import (
    BALANCED,
    CONTROL,
    LATE,
    PULSE,
    TARGET,
    make_pulse,
    replace_in_copy,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "docs/dividend-lab/s2"


def table(name):
    with (REPORT / f"{name}.csv").open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


class ReplayTests(unittest.TestCase):
    def test_manual_events_are_not_part_of_the_replay_args(self):
        args = TARGET.args()
        self.assertNotIn("--audit", args)
        self.assertNotIn("--check-interval", args)
        self.assertIn("--pressure-log", args)
        self.assertIn("--attribution", args)
        self.assertIn("quiet", args)
        self.assertEqual(args[args.index("--threads") + 1], "1")

    def test_extra_noise_balanced_and_shared(self):
        with TemporaryDirectory() as folder:

            def draw(arm, rep):
                return np.fromfile(
                    make_pulse(Path(folder), arm, rep), dtype=np.uint8
                ).reshape(4005, 1000)

            for scale in ("slow", "fast"):
                panel = draw("private_" + scale, 1)
                self.assertTrue(np.array_equal(panel, draw("group_" + scale, 1)))
                self.assertTrue((panel.sum(axis=1) == 500).all())
                self.assertTrue(np.all(panel <= 1))
                self.assertFalse(np.array_equal(panel, draw("group_" + scale, 2)))
                fixed = panel.reshape(4005, 10, 100)
                self.assertEqual((fixed == fixed[:, :, :1]).all(), scale == "slow")
                if scale == "slow":
                    for arm in BALANCED:
                        self.assertTrue(np.array_equal(panel, draw(arm, 1)))
                with self.assertRaises(FileExistsError):
                    draw("private_" + scale, 1)

    def test_prefix_rejects_other_stock_changed_before_cut(self):
        def example():
            def stocks():
                return [[0] * 3000 for _ in range(10)]

            return {
                "bars": {"width": 5, "stocks": list(range(10)), "bars": stocks()},
                "flows": stocks(),
                "pressure": stocks(),
            }

        a, b = example(), example()
        b["flows"][1][4] = 12345
        verify_prefix(a, b, 20)
        b["pressure"][8][3] = 1
        with self.assertRaisesRegex(RuntimeError, "pressure on S9"):
            verify_prefix(a, b, 20)
        with self.assertRaisesRegex(RuntimeError, "incomplete bar"):
            verify_prefix(a, b, 21)

    def test_source_patch_must_be_unique(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "crates").mkdir()
            source = root / "crates/demo.rs"
            source.write_text("xyz xyz", encoding="utf8")
            for key in ("xyz", "absent"):
                with self.assertRaisesRegex(RuntimeError, "unexpected source"):
                    replace_in_copy(root, "demo.rs", [(key, "abc")])
            self.assertEqual(source.read_text(encoding="utf8"), "xyz xyz")


class PublishedTests(unittest.TestCase):
    def test_original_endpoints_match_horizon_tape(self):
        raw = np.asarray(unpack(package(REPORT.parent / "horizon"), SEED, 2))
        a = raw[11980 // 5 : 13000 // 5]
        v = a[:, 4].reshape(-1, 4).sum(axis=1)
        price = a[:, 5].reshape(-1, 4).sum(axis=1) / v
        self.assertEqual(v[1:].sum(), 203891)
        self.assertEqual(a[4:, 6].sum(), 52901)
        row = table("pulse")[0]
        self.assertEqual(row["arm"], "unchanged")
        self.assertAlmostEqual(
            range_pct(price[1:]), float(row["inner_range_pct"]), places=6
        )
        self.assertAlmostEqual(
            range_pct(price), float(row["with_boundary_pct"]), places=6
        )
        self.assertEqual(round(range_pct(price[1:]), 2), 0.37)
        self.assertEqual(round(range_pct(price), 2), 0.39)
        self.assertEqual(round(range_pct([a[4:, 2].min(), a[4:, 3].max()]), 2), 0.96)
        w = table("windows")
        self.assertEqual(len(w), 1350)
        self.assertEqual(
            (int(w[1]["seed"]), int(w[1]["stock"]), int(w[1]["start"])),
            (SEED, 2, 12000),
        )
        rates = {int(x["ticks"]): x for x in table("intervals") if x["stage"] == "0"}
        self.assertEqual(
            int(rates[1000]["below_half"]), sum(float(x["inner_pct"]) < 0.5 for x in w)
        )
        self.assertEqual(int(rates[100]["n"]), 13500)

    def test_peak_is_a_sale_into_a_resting_bid(self):
        rows = table("peak_prints")
        high = max(rows, key=lambda r: float(r["price"]))
        self.assertEqual(
            [
                high[k]
                for k in (
                    "tick",
                    "price",
                    "shares",
                    "initiator",
                    "buyer",
                    "seller",
                    "chase",
                    "ambiguous",
                )
            ],
            ["13250", "18.91", "8", "sell", "flow", "shield", "1", "0"],
        )
        at_high = [r for r in rows if r["tick"] == "13250"]
        tail = at_high[at_high.index(high) + 1 :]
        self.assertEqual(len(tail), 19)
        self.assertEqual(sum(r["initiator"] == "sell" for r in tail), 18)
        self.assertTrue(all(r["initiator"] == "sell" for r in tail[:11]))
        self.assertEqual(sum(int(r["shares"]) for r in tail[:11]), 55)
        self.assertEqual(tail[-1]["price"], "18.69")
        for r in table("ticks"):
            if r["arm"] != "unchanged" or not 13249 <= int(r["tick"]) <= 13254:
                continue
            prints = [x for x in rows if x["tick"] == r["tick"]]
            self.assertEqual(int(r["volume"]), sum(int(x["shares"]) for x in prints))
            self.assertEqual(
                int(r["sprint_filled"]),
                sum(int(x["shares"]) for x in prints if int(x["fast"])),
            )
            self.assertEqual(int(r["close"]), round(float(prints[-1]["price"]) * 100))

    def test_comparisons_and_limits(self):
        groups = {row["arm"]: row for row in table("controls")}
        late = {row["arm"]: row for row in table("late")}
        self.assertEqual(set(groups), set(CONTROL))
        self.assertEqual(set(late), set(LATE))
        for key in groups["unchanged"].keys() & late["unchanged"].keys():
            self.assertEqual(groups["unchanged"][key], late["unchanged"][key])
        for key in ("peak", "peak_tick", "close_13249", "close_13250"):
            self.assertEqual(groups["unchanged"][key], groups["rotate"][key])
        self.assertEqual(groups["ioc"]["passive_70"], "0")
        self.assertEqual(groups["no_profit"]["profit_70"], "0")
        self.assertEqual(late["no_profit_at_peak"]["profit_10"], "0")
        self.assertEqual(late["unchanged"]["capacity_prior5"], "641")
        self.assertEqual(late["capacity_at_peak"]["decisions_prior5"], "940")
        for row in groups.values():
            if row["cut"]:
                self.assertGreaterEqual(
                    int(row["first_changed_5t_start"]), int(row["cut"])
                )

    def test_every_random_path_included(self):
        for filename, names in (("pulse", PULSE), ("balanced", BALANCED)):
            stats = table(filename)
            candles = table(filename + "_candles")
            self.assertEqual(
                {(r["arm"], int(r["rep"])) for r in stats if r["arm"] != "unchanged"},
                {(arm, i) for arm in names for i in range(5)},
            )
            self.assertEqual(len(candles), len(stats) * 50)
            for r in stats:
                seq = [
                    c for c in candles if (c["arm"], c["rep"]) == (r["arm"], r["rep"])
                ]
                self.assertEqual(
                    [int(c["end"]) for c in seq], list(range(12019, 13000, 20))
                )
                self.assertEqual(int(r["turnover"]), sum(int(c["volume"]) for c in seq))
                self.assertAlmostEqual(
                    float(r["inner_range_pct"]),
                    range_pct([float(c["vwap"]) for c in seq]),
                    places=5,
                )
                if filename == "balanced":
                    self.assertEqual(float(r["center_added_std"]), 0.0)
                    self.assertTrue(all(float(c["center_change"]) == 0.0 for c in seq))


if __name__ == "__main__":
    unittest.main()
