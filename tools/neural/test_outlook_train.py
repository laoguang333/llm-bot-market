"""Run with the PyTorch interpreter. No external data needed."""

import unittest

from outlook_train import FLIP, Outlook, correction, nn, np, optimize, targets, torch
from outlook_turns import conditional, turns


class FutureLearning(unittest.TestCase):
    def test_turns_require_a_nonzero_past_and_future_move(self):
        values = turns(
            np.array([0, 1, -1, -1, 1]),
            np.array([1, -1, 0, 1, 1]),
            np.array([1, 1, 1, 1, -1]),
            np.array([1, -1, 1, 1, 1]),
        )
        self.assertEqual(
            values,
            {
                "n": 3,
                "turns": 2,
                "called": 2,
                "hits": 2,
                "flat_called": 2,
                "flat_hits": 1,
                "disagreements": 2,
                "wins": 2,
            },
        )

    def test_conditional_readout_separates_volume_from_direction(self):
        mask = np.array([True, True, False, True])
        y = torch.tensor([0, 10, 14, 7])
        p = torch.nn.functional.one_hot(y, num_classes=15).float() * 100
        z = conditional(mask, y, {"model": p}, -np.ones((4, 8)))
        self.assertEqual(z["both_fell"], 3)
        np.testing.assert_allclose(z["model"], z["observed"], atol=1e-7)
        self.assertAlmostEqual(z["model"][0], 2 / 3)
        self.assertAlmostEqual(z["model"][1], 0)

    def test_reflecting_price_reverses_trends_pressure_and_concessions(self):
        net = Outlook(243).requires_grad_(False)
        x = torch.randn(24, 2, 40)
        a, b, c = net(x, torch.zeros(15))
        u, v, w = net(x.flip(1), torch.zeros(15))
        torch.testing.assert_close(a, u[:, FLIP])
        torch.testing.assert_close(b[:, :, :2], v[:, :, :2].flip(3))
        torch.testing.assert_close(b[:, :, 2:], v[:, :, 2:].flip(2))
        torch.testing.assert_close(c, -w)
        bridge = nn.Sequential(nn.Linear(12, 16), nn.Tanh(), nn.Linear(16, 15))
        torch.testing.assert_close(
            correction(bridge, c), correction(bridge, w)[:, FLIP]
        )

    def test_future_masks_exclude_held_out_and_rollover_outcomes(self):
        rng = np.random.default_rng(4811)
        data = rng.normal(size=(128, 3, 8)).astype("f")
        valid = rng.random((128, 3)) > 0.2
        n = 80
        torch.manual_seed(428)
        x = torch.randn(n, 2, 40)
        y = torch.randint(15, (n,))

        def train():
            a, b, cuts = targets(data, valid, n)
            model = optimize(
                "joint", x, torch.zeros(15), y, (a, b), torch.tensor(valid[:n]), 2, 16
            )
            return cuts, model.state_dict()

        cuts, weights = train()
        data[n:] *= -100
        data[~valid] += 100
        updated, other = train()
        self.assertEqual(cuts, updated)
        for k in weights:
            torch.testing.assert_close(weights[k], other[k], rtol=0, atol=0)


if __name__ == "__main__":
    unittest.main()
