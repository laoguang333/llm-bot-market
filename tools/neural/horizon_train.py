"""Train four additive networks and export a bounded, price-free order library."""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
if os.name == "nt":
    from build_release import windows_build_budget

    windows_build_budget()

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

CODES = ["v", "l", "pp", "p", "bu"]
K = 60
REVERSE = np.arange(K).reshape(-1, 5)[:, ::-1].flatten()
FLIP = [4 + j * 8 + i for j in range(4) for i in (1, 3, 4)] + [3]


def reflected(x):
    y = x.copy()
    y[:, [0, 1]] = x[:, [1, 0]]
    y[:, FLIP] *= -1
    return y


def library(tape, target, rng):
    rev = tape[:, :, [0, 3, 4, 1, 2]].copy()
    rev[:, :, 0] *= -1
    tape = np.concatenate([tape, rev])
    labels = np.concatenate([target, REVERSE[target]])
    sizes, pools = [], []
    for k in range(K):
        if k > REVERSE[k]:
            mirror = pools[REVERSE[k]][:, :, [0, 3, 4, 1, 2]].copy()
            mirror[:, :, 0] *= -1
            pools.append(mirror)
            sizes.append(len(mirror))
            continue
        group = np.flatnonzero(labels == k)
        size = min(len(group), 24)
        if k == REVERSE[k]:
            picked = tape[rng.choice(group, size=size // 2, replace=False)]
            mirror = picked[:, :, [0, 3, 4, 1, 2]].copy()
            mirror[:, :, 0] *= -1
            packet = np.concatenate([picked, mirror])
        else:
            packet = tape[rng.choice(group, size=size, replace=False)]
        pools.append(packet)
        sizes.append(len(packet))
    blob = np.concatenate(pools).astype("<i4").tobytes()
    return sizes, blob


class Ensemble(nn.Module):
    def __init__(self):
        super().__init__()
        self.scales = nn.ModuleList(
            [
                nn.Sequential(nn.Linear(12, 16), nn.Tanh(), nn.Linear(16, K))
                for _ in range(4)
            ]
        )

    def forward(self, x):
        # x includes the reflected observation. Restore class orientation before adding.
        outputs = []
        for j, net in enumerate(self.scales):
            raw = net(torch.cat([x[:, :, :4], x[:, :, 4 + 8 * j : 12 + 8 * j]], dim=2))
            outputs.append((raw[:, 0] + raw[:, 1, REVERSE]) * 0.5)
        return torch.stack(outputs, dim=1)


def export(net):
    def layer(item):
        return {
            "weight": item.weight.detach().numpy().reshape(-1).tolist(),
            "bias": item.bias.detach().numpy().tolist(),
        }

    return [{"input": layer(s[0]), "output": layer(s[2])} for s in net.scales]


def train(code, args):
    seed = 87131 + CODES.index(code)
    torch.manual_seed(seed)
    data = np.load(args.data / f"{code}.npz")
    meta = json.loads((args.data / f"{code}.json").read_text("utf8"))
    fit = data["day"] < 20261001
    assert int(fit.sum()) == meta["train"] == len(data["train_tape"])
    labels = data["lab"]
    sizes, blob = library(data["train_tape"], labels[fit], np.random.default_rng(seed))
    counts = np.bincount(labels[fit], minlength=K)
    base = (counts + counts[REVERSE]).astype(float) + 1.0
    base = torch.tensor(np.log(base / base.sum()), dtype=torch.float32)
    x = np.stack([data["x"], reflected(data["x"])], axis=1)
    mu = x[fit].mean((0, 1))
    sd = np.maximum(x[fit].std((0, 1)), 1.0e-4)
    x = torch.tensor(np.clip((x - mu) / sd, -5, 5), dtype=torch.float32)
    xf = x[fit]
    y = torch.tensor(labels, dtype=torch.long)
    yf = y[fit]
    model = Ensemble()
    opt = torch.optim.AdamW(model.parameters(), lr=0.005, weight_decay=0.01)
    for epoch in range(12):
        if epoch == 9:
            opt.param_groups[0]["lr"] = 0.001
        for ids in torch.randperm(len(xf)).split(1024):
            v = model(xf[ids])
            loss = F.cross_entropy(base + v.sum(1), yf[ids])
            loss = loss + 0.5 * F.cross_entropy(base + v[:, 0], yf[ids])
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    with torch.inference_mode():
        out = model(x[~fit])
        scores = {
            "prior": base.expand(len(out), -1),
            "short": base + out[:, 0],
            "multi": base + out.sum(1),
        }
        stats = {k: float(F.cross_entropy(s, y[~fit])) for k, s in scores.items()}
        # Parity check uses a training row, never a future evaluation feature.
        checks = [
            {
                "x": data["x"][j].tolist(),
                "logits": (base + model(x[j : j + 1])[0].sum(0)).tolist(),
            }
            for j in np.flatnonzero(fit)[[0, 31]]
        ]
    assert min(sizes) > 0, "missing a class in the training library"
    packed = {
        "version": 1,
        "code": code,
        "depth": meta["depth"],
        "refill": meta["refill"],
        "sizes": sizes,
        "scales": export(model),
        "bias": base.tolist(),
        "center": mu.tolist(),
        "scale": sd.tolist(),
        "checks": checks,
    }
    (args.models / f"{code}.bin").write_bytes(blob)
    (args.models / f"{code}.json").write_text(
        json.dumps(packed, allow_nan=False, separators=(",", ":")) + "\n", "utf8"
    )
    print(code, stats, flush=True)
    return dict(
        **meta,
        seed=seed,
        loss=stats,
        packets=sum(sizes),
        bin_sha256=hashlib.sha256(blob).hexdigest(),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "runs/horizon-data")
    p.add_argument("--models", type=Path, default=ROOT / "models/retail-horizons")
    args = p.parse_args()
    torch.set_num_threads(3)
    torch.set_num_interop_threads(1)
    args.models.mkdir(parents=True, exist_ok=True)
    results = {c: train(c, args) for c in CODES}
    (args.models / "fit.json").write_text(
        json.dumps(results, indent=2, allow_nan=False) + "\n", "utf8"
    )


if __name__ == "__main__":
    main()
