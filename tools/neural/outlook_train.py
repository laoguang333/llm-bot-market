"""Supervise longer outcomes without feeding realized futures to the plan sampler."""

import argparse
import json
from functools import lru_cache
from pathlib import Path

from memory_train import FLIP, ROOT, F, K, export, nn, np, torch, weights
from outlook_data import HORIZONS
from plan_train import CODES

POLICIES = ("pressure", "indicator", "joint", "cascade")
# Per horizon active imbalance and replenishment reverse their bins. Favorable
# and adverse extremes trade places but their size bins keep the same order.
MIRROR = torch.tensor([2, 1, 0, 5, 4, 3, 9, 10, 11, 6, 7, 8])


@lru_cache
def permutation(device):
    return FLIP.to(device), MIRROR.to(device)


def targets(z, valid, n):
    labels = np.zeros((*valid.shape, 4), dtype="i8")
    edges = []
    for j in range(3):
        training = z[:n, j][valid[:n, j]]
        assert len(training)
        cuts = []
        for i in range(2):
            q = float(np.quantile(abs(training[:, i]), 1 / 3))
            cuts.append(q)
            labels[:, j, i] = np.searchsorted([-q, q], z[:, j, i], side="left")
            labels[:, j, i][np.abs(z[:, j, i]) <= q] = 1
        bins = np.quantile(training[:, 2:4], [1 / 3, 2 / 3])
        labels[:, j, 2:] = np.searchsorted(bins, z[:, j, 2:4])
        edges.append([*cuts, *bins.tolist()])
    return (
        torch.tensor(labels),
        torch.tensor(np.sign(z[:, :, 4:]), dtype=torch.float32),
        edges,
    )


def sym_class(a, prior):
    return prior + 0.5 * (a[:, 0] + a[:, 1, permutation(a.device)[0]])


def sym_flow(a):
    z = a.reshape(-1, 2, 3, 12)
    return ((z[:, 0] + z[:, 1, :, permutation(a.device)[1]]) * 0.5).reshape(-1, 3, 4, 3)


def sym_signal(a):
    return 0.5 * (a[:, 0] - a[:, 1])


def correction(net, signal):
    # Only predictions enter the second stage. Its separate parameters never
    # back-propagate into the indicator forecast. Mirror probabilities exactly.
    x = torch.tanh(signal * 0.5)
    return (net(x) + net(-x)[:, permutation(x.device)[0]]) * 0.5


class Outlook(nn.Module):
    def __init__(self, seed):
        super().__init__()
        torch.manual_seed(seed)
        self.input = nn.Linear(40, 16)
        self.output = nn.Linear(16, K)
        # Adding heads must not change the sequence of mini-batches.
        state = torch.get_rng_state()
        self.flow = nn.Linear(16, 36)
        self.signal = nn.Linear(16, 12)
        torch.set_rng_state(state)

    def forward(self, x, prior):
        h = self.input(x).tanh()
        return (
            sym_class(self.output(h), prior),
            sym_flow(self.flow(h)),
            sym_signal(self.signal(h)),
        )

    def package(self, mode):
        return {
            "input": export(self.input),
            "output": export(self.output),
            "flow": None if mode == "indicator" else export(self.flow),
            "signal": None if mode == "pressure" else export(self.signal),
        }


def optimize(mode, x, prior, y, future, valid, epochs, seed, device="cpu"):
    flow, signal = future
    net = Outlook(seed).to(device)
    opt = torch.optim.AdamW(
        net.parameters(), lr=0.006, weight_decay=0.04, fused=device == "cuda"
    )
    n = len(y)
    # Only valid labels contribute. The main order loss still sees every row.
    for _ in range(epochs):
        for ids in torch.randperm(n).to(device).split(2048):
            logits, f, s = net(x[ids], prior)
            loss = F.cross_entropy(logits, y[ids], label_smoothing=0.03)
            ok = valid[ids].unsqueeze(-1)
            if mode != "indicator":
                ce = F.cross_entropy(
                    f.flatten(0, 2), flow[ids].flatten(), reduction="none"
                ).reshape(-1, 3, 4)
                loss = loss + 0.35 * (ce * ok).sum() / (ok.sum() * 4).clamp_min(1)
            if mode != "pressure":
                signed = signal[ids]
                known = ok & (signed != 0)
                err = F.softplus(-signed * s.reshape(-1, 3, 4))
                loss = loss + 0.35 * (err * known).sum() / known.sum().clamp_min(1)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    return net.requires_grad_(False)


def fit_bridge(net, x, prior, y, seed, device="cpu"):
    # Train the optional residual using the joint model's own frozen forecasts,
    # including its mistakes. No access to any future indicator labels here.
    torch.manual_seed(seed + 7000)
    bridge = nn.Sequential(nn.Linear(12, 16), nn.Tanh(), nn.Linear(16, K)).to(device)
    logits, _, signal = net(x, prior)
    opt = torch.optim.AdamW(
        bridge.parameters(), lr=0.003, weight_decay=0.1, fused=device == "cuda"
    )
    for _ in range(3):
        for ids in torch.randperm(len(y)).to(device).split(2048):
            adjustment = correction(bridge, signal[ids])
            loss = F.cross_entropy(
                logits[ids] + adjustment, y[ids], label_smoothing=0.03
            )
            loss = loss + 0.05 * adjustment.square().mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    return bridge.requires_grad_(False)


def primary(logits, y, base):
    p = logits.softmax(1)
    direction = p.reshape(-1, 3, 5).sum(1)
    return {
        "loss": float(F.cross_entropy(logits, y)),
        "side_loss": float(F.nll_loss(direction.log(), y % 5)),
        "tv": float((p - base.softmax(1)).abs().sum(1).mean() / 2),
    }


def restore(layer, src):
    layer.load_state_dict(
        {
            k: torch.tensor(src[k]).reshape(v.shape)
            for k, v in layer.state_dict().items()
        }
    )


def normalize(x, base):
    raw = np.stack([x, x * np.tile([-1, 1], 20)], axis=1)
    return torch.tensor(
        np.clip((raw - base["center"]) / base["scale"], -5, 5), dtype=torch.float32
    )


def signal_stats(pred, actual, flat, slope):
    # Ignore exact ties. A flat prediction (or flat last move) scores half.
    def hit(d, y):
        return float(((np.sign(d) * np.sign(y) + 1) * 0.5).mean())

    stats = []
    for k in range(4):
        y = actual[:, k]
        ok = y != 0
        if not ok.any():
            stats.append(None)
            continue
        y = y[ok]
        a = pred[ok, k]
        result = {
            "n": len(y),
            "hit": hit(a, y),
            "brier": float(
                np.mean((1 / (1 + np.exp(-a.astype(float))) - (y > 0)) ** 2)
            ),
        }
        if k < 2:
            result["flat"] = hit(flat[ok, k], y)
            result["slope"] = hit(slope[ok, k], y)
        stats.append(result)
    return stats


def score(net, mode, rows, prior, x, aux, valid, n, flat, slope):
    flow, target = aux
    _, orders, pred = net(x[rows], prior)
    pred = pred.numpy().reshape(-1, 3, 4)
    report = []
    for j, h in enumerate(HORIZONS):
        mask = valid[rows, j]
        z = {"bars": h, "n": int(mask.sum()), "train": int(valid[:n, j].sum())}
        if mode != "pressure":
            z["signal"] = signal_stats(
                pred[mask, j],
                target[rows, j][mask].numpy(),
                flat[rows, j][mask],
                slope[rows][mask],
            )
        if mode != "indicator":
            y = flow[rows, j][mask]
            f = orders[mask, j]
            train = flow[:n, j][valid[:n, j]]
            z["loss"] = []
            z["prior"] = []
            for k in range(4):
                freq = torch.bincount(train[:, k], minlength=3).float() + 1
                z["loss"].append(float(F.cross_entropy(f[:, k], y[:, k])))
                z["prior"].append(float(-torch.log(freq[y[:, k]] / freq.sum()).mean()))
        report.append(z)
    return report


def head(data, base, meta, device):
    n, seed = meta["train"], meta["seed"]
    x, day, valid, future = (data[k] for k in ("x", "day", "valid", "future"))
    y = torch.tensor(data["y"])
    rows = np.flatnonzero((day >= 20261001) & data["sparse"])
    assert (
        len(rows) == meta["aligned_test"]
        and np.all(day[:n] < 20261001)
        and np.all(day[n:] >= 20261001)
    )
    z = normalize(x, base)
    prior = torch.tensor(base["bias"])
    flow, signal, thresholds = targets(future, valid, n)
    aux = (flow, signal)
    valid = torch.tensor(valid)
    # Read the exact shipped classifier for the paired control.
    old = Outlook(seed)
    for name in ("input", "output"):
        restore(getattr(old, name), base["nets"][2][name])
    old.requires_grad_(False)
    ref = old(z[rows], prior)[0]
    metrics = {"macd": primary(ref, y[rows], ref)}
    assert abs(metrics["macd"]["loss"] - meta["metrics"]["macd"]["loss"]) < 1e-5
    checks = [0, int(np.argmax(abs(x[:n, 38])))]
    cases = [{"x": x[k].tolist(), "logits": [], "signal": []} for k in checks]
    heads = []
    train_x, train_y, train_ok = (u[:n].to(device) for u in (z, y, valid))
    future = tuple(u[:n].to(device) for u in aux)
    bias = prior.to(device)
    for mode in POLICIES[:3]:
        net = optimize(
            mode, train_x, bias, train_y, future, train_ok, meta["epochs"], seed, device
        ).cpu()
        heads.append(net.package(mode))
        scores, _, pred = net(z[rows], prior)
        metrics[mode] = primary(scores, y[rows], ref)
        metrics[mode]["forecast"] = score(
            net, mode, rows, prior, z, aux, valid, n, data["flat"], data["slope"]
        )
        outs, _, sig = net(z[checks], prior)
        for i, c in enumerate(cases):
            c["logits"].append(outs[i].tolist())
            if mode != "pressure":
                c["signal"].append(sig[i].sigmoid().tolist())
    # The last trained mode is joint. Cascade changes only the readout.
    bridge = fit_bridge(net.to(device), train_x, bias, train_y, seed, device).cpu()
    cascade = scores + correction(bridge, pred)
    metrics["cascade"] = primary(cascade, y[rows], ref)
    metrics["cascade"]["tv_joint"] = primary(cascade, y[rows], scores)["tv"]
    metrics["cascade"]["tv_neutral"] = primary(
        cascade, y[rows], scores + correction(bridge, torch.zeros_like(pred))
    )["tv"]
    for c, out in zip(cases, outs + correction(bridge, sig), strict=True):
        c["logits"].append(out.tolist())
    stats = {
        "device": device,
        "seconds": meta["seconds"],
        "seed": seed,
        "epochs": meta["epochs"],
        "aligned": len(rows),
        "valid_next_day": data["next_day"][rows].sum(0).tolist(),
        "bins": thresholds,
        "metrics": metrics,
    }
    return {
        "seconds": meta["seconds"],
        "heads": heads,
        "bridge": weights(bridge),
        "checks": cases,
    }, stats


def train(code, root, dest, device):
    meta = json.loads((ROOT / "models/retail-memory/fit.json").read_text("utf8"))[code]
    base = json.loads((ROOT / f"models/retail-memory/{code}.json").read_text("utf8"))
    raw = json.loads((root / f"{code}.json").read_text("utf8"))
    assert all(
        meta[k] == raw[k]
        for k in ("early_sha256", "sha256", "warm", "tick", "snapshot")
    )
    heads = []
    report = []
    for h, m in zip(base["heads"], meta["heads"], strict=True):
        with np.load(root / f"{code}-{h['seconds'] * 2}.npz") as data:
            model, row = head(data, h, m, device)
        heads.append(model)
        report.append(row)
        print(
            code,
            h["seconds"],
            [round(v["loss"], 5) for v in row["metrics"].values()],
            flush=True,
        )
    (dest / f"{code}.json").write_text(
        json.dumps(
            {"version": 1, "code": code, "clocks": heads},
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
        "utf8",
    )
    (dest / f"{code}.fit.json").write_text(
        json.dumps(report, allow_nan=False, indent=2) + "\n", "utf8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "runs/plan-outlook-data")
    parser.add_argument("--models", type=Path, default=ROOT / "models/retail-outlook")
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = parser.parse_args()
    args.models.mkdir(parents=True, exist_ok=True)
    torch.set_num_threads(1 if args.device == "cuda" else 2)
    torch.set_num_interop_threads(1)
    for code in args.codes:
        train(code, args.data, args.models, args.device)
