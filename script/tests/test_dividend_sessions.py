"""Synthetic errors that must not pass the offline session checks."""

import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from script.dividend.audit.sessions import apply_factors, verify_capital


class SessionCheck(unittest.TestCase):
    def test_factors_keep_signed_fractional_cents_and_news_timing(self):
        def leg(start, end, a, b, shape):
            return {"start": start, "end": end, "from": a, "to": b, "shape": shape}

        level = leg(0, 80, 0, 0, "level")
        paths = {
            "market": [leg(0, 500, 0, -24, "accelerate")],
            "rotation": [leg(0, 200, 0, 15, "decelerate")],
            "firms": [[level, leg(80, 280, i, i, "level")] for i in range(5)],
        }
        values = np.zeros((5, 110), dtype=np.int64)
        rule = {"period": 100, "closed": 20}
        apply_factors(values, 3, rule, paths)
        # At t=100, aggregate demand truncates to -2 and rotation to 33.
        self.assertEqual(list(values[:, 100]), [31, 34, -29, -26, 10])
        paths["firms"][1][-1]["end"] = 279
        with self.assertRaisesRegex(ValueError, "report timing"):
            apply_factors(values, 3, rule, paths)

    def test_unreleased_cash_may_not_be_spent_or_returned(self):
        result = {
            "settings": {
                "five": {
                    "capital": {"entry_cents": 0},
                    "reinvestment": {"period": 100, "redeem_pct": 25, "pct": 60},
                }
            },
            "ticks": 200,
            "max_tick_skew": 4,
            "roster": {"entries": 0},
            "client_funds": {
                "harvested": 300,
                "subscribed": 60,
                "returned": 4,
                "outstanding": 56,
                "overdue": 11,
                "late_accounts": 1,
                "admissions": 0,
            },
        }
        people = [
            {
                "id": 0,
                "policy": {},
                "eligible": True,
                "statement": {"withdrawn": 300},
                "client_funds": {
                    "collected": 300,
                    "subscribed": 0,
                    "returned": 0,
                    "requested": 0,
                },
            },
            {
                "id": 1,
                "policy": {"tenure": {"generation": 0}},
                "eligible": False,
                "statement": {"deposited": 60, "withdrawn": 4, "redemption": 22},
                "client_funds": {
                    "rank": 0,
                    "collected": 0,
                    "subscribed": 60,
                    "requested": 15,
                    "returned": 4,
                },
            },
        ]
        records = [
            {
                "cutoff": 95,
                "release": 100,
                "collected": 100,
                "subscribed": 60,
                "returned": 0,
                "mandates": 1,
            },
            {
                "cutoff": 195,
                "release": None,
                "collected": 200,
                "subscribed": 0,
                "returned": 4,
                "mandates": 0,
            },
        ]
        event = {
            "tick": 100,
            "generation": 0,
            "account": 1,
            "statement": {"deposited": 60, "withdrawn": 0, "redemption": 15},
        }

        def check():
            verify_capital(Path("."), result, people, {"events": [event]})

        with patch("script.dividend.audit.sessions.read", return_value=records):
            check()
            event["tick"] = 99
            with self.assertRaisesRegex(ValueError, "out-of-period"):
                check()
            event["tick"] = 100
            records[-1]["subscribed"] = 120
            with self.assertRaisesRegex(ValueError, "client batch"):
                check()
            records[-1]["subscribed"] = 0
            people[1]["statement"]["redemption"] = 11
            with self.assertRaisesRegex(ValueError, "redemption notice"):
                check()
