"""PyTorch-side regression tests for the export and train/test boundary."""

import unittest

from ladder_score import predict
from ladder_train import fit_one, np, torch


class Exports(unittest.TestCase):
    def test_changing_future_rows_does_not_change_export(self):
        torch.set_num_threads(2)
        rng = np.random.default_rng(19)
        x = rng.normal(size=(300, 176)).astype("f")
        qty = rng.integers(1, 60, size=(300, 4, 4), dtype="i4")
        layers = np.zeros((300, 4, 3, 2), dtype="i4")
        layers[:, :, 1, :] = qty[:, :, 2:]
        rows = {
            "x": x,
            "p": np.column_stack([qty.reshape(-1, 16), np.ones((300, 8), dtype="i4")]),
            "layers": layers,
            "profile": qty[:, :, :2].copy(),
            "day": np.array([20260101] * 260 + [20261001] * 40),
            "aligned": np.ones(300, dtype=bool),
            "atr": np.full(300, 3.5),
        }

        def train():
            return fit_one(
                rows, {"train": 260, "test": 40, "seconds": 10}, 8090, "cpu", ("full",)
            )

        first = train()
        rows["x"][260:] = 900
        for key in ("p", "layers", "profile", "atr"):
            rows[key][260:] *= 5
        self.assertEqual(train(), first)
        for check in first["checks"]:
            mu, sd = predict(first, [check["x"]])
            np.testing.assert_allclose(mu[0], check["mean"], atol=1e-5)
            np.testing.assert_allclose(sd[0], check["log_sd"], atol=1e-5)
        for pool in first["library"]:
            self.assertEqual(len(pool), 128)
            self.assertTrue(all(e["atr20"] == 70 for e in pool))


if __name__ == "__main__":
    unittest.main()
