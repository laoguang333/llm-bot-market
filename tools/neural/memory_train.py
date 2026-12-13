"""Matched classifiers and a separate conditional timing/price head for frozen plans."""

import argparse
import json
from pathlib import Path

from plan_train import (
    CODES,
    REVERSE,
    ROOT,
    F,
    K,
    export,
    nn,
    np,
    pools,
    torch,
)

MODES = {"local": 24, "history": 32, "macd": 40}
FLIP = torch.as_tensor(REVERSE.copy())
ROLES = torch.arange(20).reshape(-1, 2).flip(1).flatten()


def train_mlp(seed, width, out, x, epochs, objective):
    torch.manual_seed(seed)
    net = nn.Sequential(nn.Linear(width, 16), nn.Tanh(), nn.Linear(16, out))
    opt = torch.optim.AdamW(net.parameters(), lr=0.006, weight_decay=0.04)
    for _ in range(epochs):
        for ids in torch.randperm(len(x)).split(2048):
            loss = objective(net(x[ids]), ids)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    return net.requires_grad_(False)


def weights(net):
    return {"input": export(net[0]), "output": export(net[2])}


def execution_targets(p):
    # For a side with no orders the time shares are undefined and have zero weight.
    q = p[:, :16].reshape(-1, 4, 4)
    total = q.sum(1, keepdims=True)
    shares = (q / np.maximum(total, 1)).reshape(-1, 16)
    mask = np.column_stack([np.tile(total[:, 0] > 0, 4), np.ones((len(p), 4))])
    return np.column_stack([shares, p[:, 16:20]]), mask


def execution(p, lab, features, n, aligned, seed, epochs, checks):
    # Learn the conditional difference from each class mean. At inference the
    # selected label is sampled, never taken from the next candle.
    a, mask = execution_targets(p)
    rev = ROLES.numpy()
    means = []
    for k in range(K):
        keep = lab[:n] == k
        reflect = lab[:n] == REVERSE[k]
        num = a[:n][keep].sum(0) + a[:n][reflect].sum(0)[rev]
        den = mask[:n][keep].sum(0) + mask[:n][reflect].sum(0)[rev]
        means.append(num / np.maximum(1, den))
    residual = (a - np.array(means)[lab]) * mask
    sq = (residual[:n] ** 2).sum(0)
    cnt = mask[:n].sum(0)
    scale = np.maximum(1e-4, np.sqrt((sq + sq[rev]) / np.maximum(1, cnt + cnt[rev])))
    y = torch.tensor(residual / scale, dtype=torch.float32)
    valid = torch.tensor(mask, dtype=torch.float32)
    ids = torch.tensor(np.stack([lab, REVERSE[lab]], axis=1))
    x = torch.cat([features, F.one_hot(ids, K).float()], dim=2)

    def sym(z):
        return (z[:, 0] + z[:, 1, ROLES]) * 0.5

    def loss(z, idx):
        return ((sym(z) - y[idx].clamp(-5, 5)).square() * valid[idx]).mean()

    net = train_mlp(seed, 40 + K, 20, x[:n], epochs, loss)

    def predict(inputs):
        return sym(net(inputs)).clamp(-2, 2)

    pred = predict(x[aligned])
    stats = {}
    for label, s in (("time", slice(16)), ("price", slice(16, 20))):
        target = y[aligned, s]
        w = valid[aligned, s]
        stats[label] = {
            "class_mse": float((target.square() * w).sum() / w.sum()),
            "conditional_mse": float(
                ((target - pred[:, s]).square() * w).sum() / w.sum()
            ),
        }
    shift = predict(x[checks]) * torch.tensor(scale, dtype=torch.float32)
    return dict(**weights(net), scale=scale.tolist()), shift.tolist(), stats


def fit_head(data, meta, seed):
    n = meta["train"]
    x, y, p, day = (data[k] for k in ("x", "y", "p", "day"))
    assert np.all(day[:n] < 20261001) and np.all(day[n:] >= 20261001)
    aligned = (day >= 20261001) & data["sparse"]
    assert aligned.sum() == meta["aligned_test"]
    # Even coordinates are signed. Both the history and MACD blocks use this convention.
    raw = np.stack([x, x * np.tile([-1, 1], 20)], axis=1)
    center = raw[:n].mean((0, 1))
    scale = np.maximum(1e-4, raw[:n].std((0, 1)))
    features = torch.tensor(np.clip((raw - center) / scale, -5, 5), dtype=torch.float32)
    counts = np.bincount(y[:n], minlength=K)
    prob = counts + counts[REVERSE] + 1.0
    prior = torch.tensor(np.log(prob / prob.sum()), dtype=torch.float32)
    labels = torch.tensor(y)
    epochs = {10: 8, 60: 7, 300: 5, 1800: 4}[meta["seconds"]]
    checks = [0, int(np.argmax(abs(x[:n, 38])))]
    tests = [{"x": x[i].tolist(), "k": int(y[i]), "logits": []} for i in checks]

    def scores(z):
        return prior + 0.5 * (z[:, 0] + z[:, 1, FLIP])

    def loss(z, idx):
        return F.cross_entropy(scores(z), labels[idx], label_smoothing=0.03)

    metrics = {}
    layers = []
    for name, keep in MODES.items():
        # Identical parameter count, initialization, order, epochs and templates.
        z = features.clone()
        z[:, :, keep:] = 0
        net = train_mlp(seed, 40, K, z[:n], epochs, loss)
        layers.append(weights(net))
        for test, logit in zip(tests, scores(net(z[checks])).tolist(), strict=True):
            test["logits"].append(logit)
        s = scores(net(z[aligned]))
        direction = s.softmax(1).reshape(-1, 3, 5).sum(1)
        metrics[name] = {
            "loss": float(F.cross_entropy(s, labels[aligned])),
            "side_loss": float(F.nll_loss(direction.log(), labels[aligned] % 5)),
        }
        if name == "macd":
            masked = z[aligned].clone()
            masked[:, :, 32:] = 0
            q = scores(net(masked)).softmax(1)
            metrics[name]["tv_without_signal"] = float(
                (q - s.softmax(1)).abs().sum(1).mean() / 2
            )
            masked = z[aligned].clone()
            masked[:, :, 38:] = 0
            q = scores(net(masked)).softmax(1)
            metrics[name]["tv_without_run"] = float(
                (q - s.softmax(1)).abs().sum(1).mean() / 2
            )
    exe, shift, err = execution(p, y, features, n, aligned, seed + 5000, epochs, checks)
    for t, adj in zip(tests, shift, strict=True):
        t["adjustment"] = adj
    meta.update(
        seed=seed,
        epochs=epochs,
        metrics=metrics,
        execution=err,
        repeated_train=int((abs(x[:n, 38]) >= 2).sum()),
        repeated_test=int((abs(x[aligned, 38]) >= 2).sum()),
    )
    return {
        "seconds": meta["seconds"],
        "history": meta["history"],
        "center": center.tolist(),
        "scale": scale.tolist(),
        "bias": prior.tolist(),
        "nets": layers,
        "checks": tests,
        "execution": exe,
        "plans": pools(p[:n], y[:n], np.random.default_rng(seed)),
    }


def train(code, args):
    meta = json.loads((args.data / f"{code}.json").read_text("utf8"))
    heads = []
    for i, stats in enumerate(meta["heads"]):
        with np.load(args.data / f"{code}-{stats['seconds'] * 2}.npz") as data:
            heads.append(fit_head(data, stats, 81301 + CODES.index(code) * 4 + i))
        print(
            code,
            stats["seconds"],
            [round(v["loss"], 4) for v in stats["metrics"].values()],
            flush=True,
        )
    (args.models / f"{code}.json").write_text(
        json.dumps(
            {"version": 2, "code": code, "warm": meta["warm"], "heads": heads},
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n",
        "utf8",
    )
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "runs/plan-memory-data")
    parser.add_argument("--models", type=Path, default=ROOT / "models/retail-memory")
    parser.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    args = parser.parse_args()
    if len(args.codes) != len(CODES) and args.models == ROOT / "models/retail-memory":
        parser.error("use a separate --models directory for a partial fit")
    torch.set_num_threads(3)
    torch.set_num_interop_threads(1)
    args.models.mkdir(parents=True, exist_ok=True)
    result = {c: train(c, args) for c in args.codes}
    (args.models / "fit.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )
