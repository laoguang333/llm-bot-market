"""Regression tests for the two admission paths, failures and exit stress."""
import unittest

from .league import gate, stress, risk
from .league_admit import audit


class Admission(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(count=8, active=8, trades=400, volume=6000, opening_shares=[800]*5,
                          closing_shares=[0]*5) for _ in range(5)]
        self.stats = dict(net=.10, stressed=.03, positive=4, excess=.02, sharpe=1.8,
                          sortino=2.5, mean_dd=.07, worst_dd=.10)

    def evaluate(self, **kw):
        return gate({**self.stats,**kw},self.rows,.08,.30)

    def test_paths(self):
        self.assertTrue(self.evaluate()["quality"])
        self.assertFalse(self.evaluate()["leader"])
        self.assertTrue(self.evaluate(net=.31, positive=3, sharpe=1)["passed"])
        self.assertFalse(self.evaluate(net=.30, positive=3)["passed"])
        self.assertFalse(self.evaluate(excess=0)["passed"])
        self.assertFalse(self.evaluate(sortino=1.99)["passed"])

    def test_hard_gates(self):
        for kw in [dict(net=0), dict(stressed=-.001), dict(worst_dd=.36), dict(mean_dd=.21)]:
            self.assertFalse(self.evaluate(**kw)["passed"])
        self.rows[0]["volume"]=4000
        self.assertFalse(self.evaluate(net=.50)["passed"])

    def test_exit(self):
        self.assertAlmostEqual(stress(dict(pnl=200,exit_cost=80,exit_uncovered_mark=2000,start=10000)),-.008)
        self.assertAlmostEqual(stress(dict(pnl=200,exit_cost=-80,exit_uncovered_mark=0,start=10000)),.02)

    def test_no_cross_seed_jump(self):
        stats=risk([dict(daily_equity=[100,110,99],max_drawdown=.1),
                    dict(daily_equity=[1000,1100,990],max_drawdown=.1)])
        self.assertAlmostEqual(stats["sharpe"],0)

    def test_scan(self):
        for fragment in ["std::env","unsafe {}","s[16]","panic!()","include_str!(p)","loop {}"]:
            with self.assertRaises(ValueError):
                audit("// bad\nlet v=x.variant;\n"+fragment+"; return (0,0,0)")


if __name__=="__main__":
    unittest.main()
