"""Train v5 price/volume forecasts and 4,000 individual policy heads per product."""

import json
import sys
import time
from pathlib import Path

from retail_train import DEVICE, PLAN, fit, np, policies, torch


def forward(net, x):
    z = ((x.reshape(-1, 48) - net["mean"]) / net["std"]).clip(-5, 5)
    hidden = np.tanh(z @ np.asarray(net["w"]).reshape(32, 48).T + net["bias"])
    return hidden @ np.asarray(net["out"]).reshape(4, 32).T + net["offset"]


def calibrate(net, raw, metrics):
    a, b = np.searchsorted(raw["day"], [20260101, 20260701])
    x = raw["x"][a:]
    mirror = x.copy()
    mirror[:, :, [1, 2, 14, 15]] = mirror[:, :, [2, 1, 15, 14]]
    mirror[:, :, [0, 3, 4, 6, 8, 10, 11, 12, 13, 14, 15]] *= -1
    pred = (forward(net, x) + forward(net, mirror) * [-1, -1, -1, 1]) / 2
    y = raw["y"]
    val = pred[: b - a, :3]
    gain = (val * y[a:b, :3]).sum(0) / (val**2).sum(0)
    gain = gain.clip(0, 1)
    test = pred[b - a :]
    np.testing.assert_allclose(
        ((test - y[b:]) ** 2).mean(0) ** 0.5, metrics["rmse"], atol=2e-5
    )
    metrics["calibrated_rmse"] = (
        ((test[:, :3] * gain - y[b:, :3]) ** 2).mean(0) ** 0.5
    ).tolist()
    metrics["neutral_rmse"] = ((y[b:, :3] ** 2).mean(0) ** 0.5).tolist()
    return gain.tolist(), pred[0].tolist()


def train(src, dest, code, seed):
    start = time.perf_counter()
    meta = json.loads((src / f"{code}.json").read_text("utf8"))
    with np.load(src / f"{code}.npz") as f:
        raw = dict(f)
    assert meta["code"] == code and meta["macd"] == [24, 52, 9]
    assert raw["x"].shape == (meta["rows"], 3, 16)
    torch.manual_seed(seed)
    net, metrics = fit(raw["x"].reshape(-1, 48), raw["y"], raw["day"])
    gain, check = calibrate(net, raw, metrics)
    torch.manual_seed(seed + 100)
    heads = policies(raw, meta["unit"], False)
    np.asarray(heads["private"], dtype="<f4").tofile(dest / f"{code}.bin")
    model = {
        **meta,
        "network": net,
        "direction": gain,
        "horizon": heads["horizon"],
        "mirror_check": check,
    }
    (dest / f"{code}.json").write_text(json.dumps(model, separators=(",", ":")), "utf8")
    record = {
        **meta,
        "seed": seed,
        "torch": torch.__version__,
        "device": DEVICE,
        "direction": gain,
        **metrics,
        "seconds": round(time.perf_counter() - start, 2),
    }
    (dest / f"{code}.fit.json").write_text(json.dumps(record, indent=2) + "\n", "utf8")
    print(code, record["counts"], record["seconds"], gain, flush=True)


if __name__ == "__main__":
    source, target = map(Path, sys.argv[1:])
    target.mkdir(parents=True)
    for i, c in enumerate(PLAN["products"]):
        train(source, target, c, 90001 + i)
