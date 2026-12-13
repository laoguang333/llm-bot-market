"""Fit 20 independent native-clock order-plan distributions on the training month."""

import argparse
import json
from pathlib import Path

from horizon_train import CODES, ROOT, F, nn, np, torch

K = 15
REVERSE = np.arange(K).reshape(-1, 5)[:, ::-1].flatten()


def mirror_x(x):
    return x * np.tile([-1, 1, -1, 1], x.shape[1] // 4)


def mirror_plans(p):
    # Adjacent columns are always buy and sell of the same quantity or offset.
    return p.reshape(len(p), -1, 2)[:, :, ::-1].reshape(p.shape).copy()


def pools(templates, lab, rng):
    data = np.concatenate([templates, mirror_plans(templates)])
    labels = np.concatenate([lab, REVERSE[lab]])
    groups = []
    for k, r in enumerate(REVERSE):
        if r < k:
            picked = mirror_plans(groups[r])
        else:
            ids = np.flatnonzero(labels == k)
            assert len(ids), f"missing class {k}"
            picked = data[
                rng.choice(ids, min(len(ids), 32 if k == r else 64), replace=False)
            ]
            if k == r:
                picked = np.concatenate([picked, mirror_plans(picked)])
        groups.append(picked)
    return [v.tolist() for v in groups]


def export(layer):
    return {
        "weight": layer.weight.detach().numpy().ravel().tolist(),
        "bias": layer.bias.detach().numpy().tolist(),
    }


def head(data, meta, seed):
    torch.manual_seed(seed)
    fit = data["day"] < 20261001
    aligned = (~fit) & data["sparse"]
    assert fit.sum() == len(data["train_plans"]) == meta["train"]
    p = pools(data["train_plans"], data["y"][fit], np.random.default_rng(seed))
    x = np.stack([data["x"], mirror_x(data["x"])], axis=1)
    center = x[fit].mean((0, 1))
    scale = np.maximum(x[fit].std((0, 1)), 1.0e-4)
    # Zero-pad for a fixed-size Rust matrix multiply.
    n = 24 - x.shape[-1]
    center = np.pad(center, (0, n))
    scale = np.pad(scale, (0, n), constant_values=1.0)
    x = np.pad(x, ((0, 0), (0, 0), (0, n)))
    features = torch.tensor(np.clip((x - center) / scale, -5, 5), dtype=torch.float32)
    counts = np.bincount(data["y"][fit], minlength=K)
    prior = counts + counts[REVERSE] + 1.0
    prior = torch.tensor(np.log(prior / prior.sum()), dtype=torch.float32)
    labels = torch.tensor(data["y"], dtype=torch.long)
    # No shared parameters, logits, batches or loss between clocks.
    model = nn.Sequential(nn.Linear(24, 12), nn.Tanh(), nn.Linear(12, K))
    opt = torch.optim.AdamW(model.parameters(), lr=0.006, weight_decay=0.04)

    def predict(z):
        a = model(z)
        return prior + 0.5 * (a[:, 0] + a[:, 1, REVERSE])

    fit_x = features[fit]
    fit_y = labels[fit]
    epochs = {10: 12, 60: 9, 300: 6, 1800: 4}[meta["seconds"]]
    for _ in range(epochs):
        for ids in torch.randperm(len(fit_x)).split(1024):
            loss = F.cross_entropy(
                predict(fit_x[ids]), fit_y[ids], label_smoothing=0.03
            )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
    with torch.inference_mode():
        metrics = {}
        for name, mask in (("rolling", ~fit), ("aligned", aligned)):
            y = labels[mask]
            scores = predict(features[mask])
            metrics[name] = {
                "prior": float(F.cross_entropy(prior.expand(len(y), -1), y)),
                "model": float(F.cross_entropy(scores, y)),
            }
        checks = [
            {"x": x[i, 0].tolist(), "logits": predict(features[i : i + 1])[0].tolist()}
            for i in np.flatnonzero(fit)[[0, 9]]
        ]
    meta.update(seed=seed, loss=metrics, epochs=epochs)
    return {
        "seconds": meta["seconds"],
        "history": meta["history"],
        "input": export(model[0]),
        "output": export(model[2]),
        "bias": prior.tolist(),
        "center": center.tolist(),
        "scale": scale.tolist(),
        "checks": checks,
        "plans": p,
    }


def train(code, args):
    meta = json.loads((args.data / f"{code}.json").read_text("utf8"))
    heads = []
    for i, stats in enumerate(meta["heads"]):
        with np.load(args.data / f"{code}-{stats['seconds'] * 2}.npz") as data:
            heads.append(head(data, stats, 81301 + CODES.index(code) * 4 + i))
    (args.models / f"{code}.json").write_text(
        json.dumps(
            {"version": 1, "code": code, "heads": heads},
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
        "utf8",
    )
    print(
        code,
        [[round(v, 3) for v in s["loss"]["aligned"].values()] for s in meta["heads"]],
        flush=True,
    )
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "runs/plan-data")
    parser.add_argument("--models", type=Path, default=ROOT / "models/retail-plans")
    args = parser.parse_args()
    torch.set_num_threads(3)
    torch.set_num_interop_threads(1)
    args.models.mkdir(parents=True, exist_ok=True)
    fit = {c: train(c, args) for c in CODES}
    (args.models / "fit.json").write_text(
        json.dumps(fit, indent=2, allow_nan=False) + "\n", "utf8"
    )
