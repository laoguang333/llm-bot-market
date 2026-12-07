"""Shrink directional forecasts using validation data only. No simulation targets."""

import json
import sys
from pathlib import Path

from activity_data import PLAN, ROOT, np


def predict(net, x):
    def forward(a):
        z = ((a - np.asarray(net["mean"])) / net["std"]).clip(-5, 5)
        h = np.tanh(z @ np.asarray(net["w"]).reshape(32, 45).T + net["bias"])
        return h @ np.asarray(net["out"]).reshape(4, 32).T + net["offset"]

    np.testing.assert_allclose(forward(net["input"]), net["check"], atol=1e-5)
    mirror = x.copy()
    mirror[:, :, [1, 2]] = mirror[:, :, [2, 1]]
    mirror[:, :, [13, 14]] = mirror[:, :, [14, 13]]
    mirror[:, :, [0, 3, 4, 6, 8, 11, 12, 13, 14]] *= -1
    return (
        forward(x.reshape(-1, 45))[:, :3] - forward(mirror.reshape(-1, 45))[:, :3]
    ) / 2


def fit(source, code):
    model = json.loads((ROOT / f"models/retail-v2/{code}.json").read_text())
    raw = np.load(source / f"{code}.bars.npz")
    a, b = np.searchsorted(
        raw["day"], [PLAN["train_end"] + 1, PLAN["validation_end"] + 1]
    )
    score = predict(model["full"], raw["x"][a:])
    valid, test = score[: b - a], score[b - a :]
    y = raw["y"][:, :3]
    slope = np.sum(valid * y[a:b], axis=0) / np.sum(valid**2, axis=0)
    weights = slope.clip(0, 1)

    def rmse(z):
        return np.mean((z - y[b:]) ** 2, axis=0) ** 0.5

    expected = json.loads((ROOT / f"models/retail-v2/{code}.fit.json").read_text())[
        "full"
    ]
    np.testing.assert_allclose(rmse(test), expected["rmse"][:3], atol=2e-5)
    return {
        "weights": weights.tolist(),
        "slope": slope.tolist(),
        "raw": rmse(test).tolist(),
        "calibrated": rmse(test * weights).tolist(),
        "neutral": rmse(0).tolist(),
    }


if __name__ == "__main__":
    results = {c: fit(Path(sys.argv[1]), c) for c in PLAN["products"]}
    dest = (
        Path(sys.argv[2])
        if len(sys.argv) > 2
        else ROOT / "models/retail-v3-reliability.json"
    )
    dest.write_text(json.dumps(results, indent=2) + "\n", "utf8")
    for k, d in results.items():
        print(k, d["weights"])
