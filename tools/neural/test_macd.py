import unittest

from macd_data import features, macd, np


class MacdTests(unittest.TestCase):
    def test_contract_resets_each_phase(self):
        price = np.arange(320.0) + 100
        segment = np.arange(320) >= 97
        for k in (1, 5, 30):
            full = np.stack(macd(price, k, segment))
            restarted = np.stack(macd(price[97:], k, segment[97:]))
            np.testing.assert_array_equal(full[:, 97:], restarted)
            np.testing.assert_allclose(full[2], 2 * (full[0] - full[1]))

    def test_no_future_or_legacy_fields(self):
        t = np.arange(3507)
        c = 10000 + t % 97 - 3 * (t % 13) + t // 80
        o = np.r_[c[0], c[:-1]]
        bars = np.array(
            [o, np.maximum(o, c) + t % 4, np.minimum(o, c) - t % 5, c, 23 + t % 31]
        ).T

        def encode():
            return features(bars, 4.0, macd=lambda c, k: macd(c, k, t * 0))

        x = encode()
        self.assertEqual(x.shape, (len(t), 3, 16))
        np.testing.assert_allclose(
            x[-1, :, 10:13],
            [
                [-3.52375, -2.59976, -1.84798],
                [0.09108, 0.37326, -0.56435],
                [0.24978, 0.27221, -0.04486],
            ],
            atol=0.00001,
        )
        bars[3300:, :4] += 500
        np.testing.assert_array_equal(x[3120:3300], encode()[3120:3300])


if __name__ == "__main__":
    unittest.main()
