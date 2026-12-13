"""Score changes of direction and the frozen forecast readout, without retraining."""

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from outlook_train import (
    CODES,
    HORIZONS,
    ROOT,
    Outlook,
    correction,
    nn,
    normalize,
    primary,
    restore,
)


def turns(last, actual, flat, pred):
    # A turn means opposite net movement by the horizon, not a temporary cross.
    ok = (last != 0) & (actual != 0)
    y = (last * actual < 0)[ok]
    a = (last * pred < 0)[ok]
    b = (last * flat < 0)[ok]
    return {
        "n": len(y),
        "turns": int(y.sum()),
        "called": int(a.sum()),
        "hits": int((a & y).sum()),
        "flat_called": int(b.sum()),
        "flat_hits": int((b & y).sum()),
        "disagreements": int((a != b).sum()),
        "wins": int(((a != b) & (a == y)).sum()),
    }


def side_summary(logits, mask):
    # Three size bands, each ordered from strong sell to strong buy.
    p = logits[mask].softmax(1).reshape(-1, 3, 5).sum(1)
    return [float(p[:, :2].sum(1).mean()), float(p[:, 3:].sum(1).mean())]


def conditional(mask, y, predictions, future):
    if not mask.any():
        return {"n": 0}
    k = y[mask] % 5
    return {
        "n": int(mask.sum()),
        "both_fell": int((future[mask, 4:6] < 0).all(1).sum()),
        "active": float(future[mask, 0].mean()),
        "passive": float(future[mask, 1].mean()),
        "observed": [float((k < 2).float().mean()), float((k > 2).float().mean())],
        **{key: side_summary(logits, mask) for key, logits in predictions.items()},
    }


@torch.inference_mode()
def evaluate(data, base, clock, scores):
    ok = (data["day"] >= 20261001) & data["sparse"]
    raw = data["x"][ok]
    x = normalize(raw, base)
    y = torch.tensor(data["y"][ok])
    net = Outlook(0)
    for name in ("input", "output", "flow", "signal"):
        restore(getattr(net, name), clock["heads"][2][name])
    bridge = nn.Sequential(nn.Linear(12, 16), nn.Tanh(), nn.Linear(16, 15))
    for name, layer in zip(("input", "output"), (bridge[0], bridge[2]), strict=True):
        restore(layer, clock["bridge"][name])
    plain, _, z = net(x, torch.tensor(base["bias"]))
    full = plain + correction(bridge, z)
    neutral = plain + correction(bridge, torch.zeros_like(z))
    for name, logits in [("cascade", full), ("joint", plain)]:
        assert abs(primary(logits, y, plain)["loss"] - scores[name]["loss"]) < 1e-5
    result = {"neutral": primary(neutral, y, full)}
    assert abs(result["neutral"]["tv"] - scores["cascade"]["tv_neutral"]) < 1e-6
    valid = data["valid"][ok]
    # At an identical decision point, turn just the two six-bar probabilities
    # to 50%, then all twelve. Keep the trained readout and shared features.
    j = HORIZONS.index(6)
    cut = z.clone()
    cut[:, 4 * j : 4 * j + 2] = 0
    predictions = {
        "joint": plain,
        "neutral": neutral,
        "no_pair": plain + correction(bridge, cut),
        "cascade": full,
    }
    down = (z[:, 4 * j : 4 * j + 2] < 0).all(1).numpy() & valid[:, j]
    future = data["future"][ok]
    for name, choose in (
        ("six_down", down),
        ("six_down_after_rise", down & (raw[:, 24] > 0)),
        ("six_all", valid[:, j]),
    ):
        result[name] = conditional(choose, y, predictions, future[:, j])
    flat = data["flat"][ok]
    slope = data["slope"][ok]
    for j, h in enumerate(HORIZONS):
        mask = valid[:, j]
        result[str(h)] = {
            name: turns(
                slope[mask, k],
                future[mask, j, k + 4],
                flat[mask, j, k],
                z[mask, j * 4 + k].numpy(),
            )
            for k, name in enumerate(("dif", "dea"))
        }
    return result


def report(data, models):
    results = {}
    for code in CODES:
        base = json.loads(
            (ROOT / f"models/retail-memory/{code}.json").read_text("utf8")
        )
        bundle = json.loads((models / f"{code}.json").read_text("utf8"))
        fit = json.loads((models / f"{code}.fit.json").read_text("utf8"))
        for b, c, r in zip(base["heads"], bundle["clocks"], fit, strict=True):
            seconds = b["seconds"]
            assert seconds == c["seconds"] == r["seconds"]
            with np.load(data / f"{code}-{seconds * 2}.npz") as arr:
                metrics = evaluate(arr, b, c, r["metrics"])
            results.setdefault(str(seconds), {})[code] = metrics
    return results


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "runs/plan-outlook-data")
    p.add_argument("--models", type=Path, default=ROOT / "models/retail-outlook")
    p.add_argument("--out", type=Path, default=ROOT / "docs/retail-outlook/turns.json")
    args = p.parse_args()
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    args.out.write_text(
        json.dumps(report(args.data, args.models), indent=2, allow_nan=False) + "\n",
        "utf8",
    )
