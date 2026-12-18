"""Fit independent conditional distributions for four next-candle order budgets.

Run with PyTorch. The fitted innovations, calendars and display sizes come only
from training rows. No simulated returns or execution outcomes enter the fit.
"""

import argparse
import json
from pathlib import Path

from horizon_train import CODES, ROOT, nn, np, torch
from ladder_budget import BUCKETS, FLIP, MODES, POOL, budgets, encode, mask

DATA = ROOT / "runs/ladder-data"
MODELS = ROOT / "models/retail-ladder"


def standardize(a, n, signed):
    center = a[:n].mean(0, dtype="f8")
    center[signed] = 0
    scale = np.maximum(1e-5, np.sqrt(((a[:n] - center) ** 2).mean(0)))
    return center.astype("f"), scale.astype("f")


def fit(x, target, n, mode, seed, epochs, device):
    torch.manual_seed(seed)
    z = torch.as_tensor(x * mask(mode), device=device)
    y = torch.as_tensor(target[:n], dtype=torch.float32, device=device)
    flip_x = torch.tensor([-1.0, 1.0], device=device).repeat(88)
    flip_out = torch.tensor([*FLIP.tolist(), 1, 1, 1, 1], device=device)
    net = nn.Sequential(nn.Linear(176, 32), nn.Tanh(), nn.Linear(32, 8)).to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=0.004, weight_decay=0.04)

    def predict(batch):
        both = net(torch.stack([batch, batch * flip_x], 1))
        raw = (both[:, 0] + both[:, 1] * flip_out) * 0.5
        return raw[:, :4], raw[:, 4:].clamp(-2.0, 1.0)

    for _ in range(epochs):
        for ix in torch.randperm(n, device=device).split(2048):
            center, log_sd = predict(z[ix])
            # Four marginal scales. Their innovations stay together on one
            # historical row, so sampling does not assume independent sides.
            loss = (log_sd + 0.5 * ((y[ix] - center) * (-log_sd).exp()).square()).mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    with torch.no_grad():
        mu, logsd = predict(z)
    return net.cpu(), mu.cpu().numpy(), logsd.cpu().numpy()


def layer(net):
    return {
        "weight": net.weight.detach().flatten().tolist(),
        "bias": net.bias.detach().tolist(),
    }


def library(mu, sd, y, n, seed):
    cuts = np.quantile(mu[:n, 0], [0.25, 0.5, 0.75]).astype("f")
    pool = []
    rng = np.random.default_rng(seed)
    for i in range(BUCKETS):
        candidates = np.flatnonzero(np.searchsorted(cuts, mu[:n, 0]) == i)
        if len(candidates) == 0:
            candidates = np.arange(n)
        pool.append(rng.choice(candidates, POOL, replace=len(candidates) < POOL))
    ix = np.asarray(pool)
    return cuts, ix, ((y[ix] - mu[ix]) / sd[ix]).astype("f")


def fit_one(data, meta, seed, device, modes):
    x, p = data["x"], data["p"]
    n = meta["train"]
    assert (data["day"][:n] < 20261001).all() and (data["day"][n:] >= 20261001).all()
    assert data["aligned"][n:].all() and len(x) == n + meta["test"]
    qty = budgets(p)
    y = encode(qty)
    center, scale = standardize(x, n, slice(None, None, 2))
    cy, sy = standardize(y, n, slice(1, None, 2))
    normalized = np.clip((x - center) / scale, -5, 5)
    target = ((y - cy) / sy).astype("f")
    cap = qty[:n].reshape(n, 2, 2).sum(2).max(0)
    library_rows = []
    tests = [0, int(np.abs(x[:n, -2]).argmax())]
    epochs = {10: 9, 60: 8, 300: 7, 1800: 6}[meta["seconds"]]
    meta.update(seed=seed, epochs=epochs, metrics={})
    for mode in modes:
        net, mu, logsd = fit(normalized, target, n, mode, seed, epochs, device)
        sd = np.exp(logsd)
        error = target[n:] - mu[n:]
        meta["metrics"][mode] = {
            "mse": np.mean(error**2, axis=0, dtype="f8").tolist(),
            "nll": np.mean(
                logsd[n:] + 0.5 * (error / sd[n:]) ** 2, axis=0, dtype="f8"
            ).tolist(),
        }
        if mode != "full":
            continue
        cuts, ix, residual = library(mu, sd, target, n, seed + 3000)
        levels = data["layers"]
        profile = data["profile"]
        atr = data["atr"]
        for group, residuals in zip(ix, residual, strict=True):
            library_rows.append(
                [
                    {
                        "raw": p[j].tolist(),
                        "layers": levels[j].flatten().tolist(),
                        "profile": profile[j].tolist(),
                        "atr20": round(float(atr[j]) * 20),
                        "residual": r.tolist(),
                    }
                    for j, r in zip(group, residuals, strict=True)
                ]
            )
        checks = [
            {"x": x[j].tolist(), "mean": mu[j].tolist(), "log_sd": logsd[j].tolist()}
            for j in tests
        ]
        weights = {"input": layer(net[0]), "output": layer(net[2])}
    return dict(
        seconds=meta["seconds"],
        center=center.tolist(),
        scale=scale.tolist(),
        y_center=cy.tolist(),
        y_scale=sy.tolist(),
        cap=cap.tolist(),
        cuts=cuts.tolist(),
        library=library_rows,
        checks=checks,
        **weights,
    )


def train(code, args):
    meta = json.loads((args.data / f"{code}.json").read_text("utf8"))
    assert meta["code"] == code and len(meta["heads"]) == 4
    heads = []
    for i, stats in enumerate(meta["heads"]):
        with np.load(args.data / f"{code}-{stats['seconds'] * 2}.npz") as data:
            head = fit_one(
                data,
                stats,
                91211 + CODES.index(code) * 4 + i,
                args.device,
                ("full",) if args.only_full else MODES,
            )
            heads.append(head)
        print(code, stats["seconds"], stats["metrics"]["full"]["mse"], flush=True)
    model = {
        "version": 1,
        "code": code,
        "warm": meta["warm"],
        "spans": meta["spans"],
        "heads": heads,
    }
    (args.models / f"{code}.json").write_text(
        json.dumps(model, allow_nan=False, separators=(",", ":")) + "\n", "utf8"
    )
    (args.models / f"{code}.fit.json").write_text(
        json.dumps(meta, allow_nan=False, indent=2) + "\n", "utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--models", type=Path, default=MODELS)
    parser.add_argument("--codes", choices=CODES, nargs="+", default=CODES)
    parser.add_argument("--only-full", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(4)
    args.models.mkdir(parents=True, exist_ok=True)
    for symbol in args.codes:
        train(symbol, args)
