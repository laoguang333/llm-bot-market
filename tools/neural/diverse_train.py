"""Train 120 independent small MLPs per product with batched matrix products."""

import json
import sys
import time
from pathlib import Path

from retail_train import DEVICE, PLAN, np, torch

COUNT, H = 120, 12
GOALS = ["short", "trend", "breakout", "reversal", "mean", "excursion"]
VIEWS = ["K", "KV", "KVB", "KVM", "KVBM"]


def masks():
    views = np.zeros((5, 16), dtype="f")
    views[:, :5] = 1
    views[1:, 5] = 1
    views[[2, 4], 6:10] = 1
    views[[3, 4], 10:13] = 1
    return np.tile(views, (1, 3))[np.arange(COUNT) // 4 % 5]


def mirror(x):
    r = x.reshape(-1, 3, 16).clone()
    r[:, :, [1, 2, 14, 15]] = r[:, :, [2, 1, 15, 14]]
    r[:, :, [0, 3, 4, 6, 8, 10, 11, 12, 13, 14, 15]] *= -1
    return r.reshape(-1, 48)


def predict(params, z):
    w, b, out, offset = params
    h = torch.tanh(torch.bmm(z, w) + b)
    raw = torch.bmm(h, out) + offset
    f, m = raw.chunk(2, dim=1)
    return torch.stack(
        ((f[:, :, 0] - m[:, :, 0]) * 0.5, (f[:, :, 1] + m[:, :, 1]) * 0.5), dim=-1
    )


def fit(raw, seed):
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    day = raw["day"]
    a, b = np.searchsorted(day, [20260101, 20260701]).tolist()

    def gpu(x):
        return torch.as_tensor(x, device=DEVICE)

    x = gpu(raw["x"].reshape(-1, 48))
    mu = x[:a].mean(0)
    sd = x[:a].std(0).clamp_min(0.05)
    z = torch.stack([((view - mu) / sd).clip(-5, 5) for view in [x, mirror(x)]], 1)
    y = gpu(raw["targets"])
    vol = gpu(raw["y"][:, 3])
    unique, index = np.unique(day[:a], return_inverse=True)
    split = (rng.permutation(len(unique)) % 4)[index]
    pools = [np.flatnonzero(split == i) for i in range(4)]
    size = gpu(np.array([len(p) for p in pools]))[
        torch.arange(COUNT, device=DEVICE) % 4, None
    ]
    lookup = gpu(np.stack([np.resize(p, max(map(len, pools))) for p in pools]))
    ids = torch.arange(COUNT, device=DEVICE)[:, None]
    goal = ids // 20
    mask = gpu(masks())[:, :, None]

    def init(*dims):
        return (torch.randn(COUNT, *dims, device=DEVICE) * 0.1).requires_grad_()

    params = [init(48, H), init(1, H), init(H, 2), init(1, 2)]
    opt = torch.optim.AdamW(params, lr=0.012)
    best = [p.detach().clone() for p in params]
    loss_min = torch.full((COUNT,), float("inf"), device=DEVICE)
    chosen = torch.zeros_like(loss_min)

    def error(ix):
        values = z[ix].transpose(1, 2).reshape(COUNT, -1, 48)
        pred = predict([params[0] * mask, *params[1:]], values)
        return (
            (pred[:, :, 0] - y[ix, goal]).square()
            + 2 * (pred[:, :, 1] - vol[ix]).square()
        ).mean(1)

    valid = gpu(rng.choice(np.arange(a, b), 4096, replace=False)).expand(COUNT, -1)
    for step in range(360):
        ix = lookup[ids % 4, (torch.rand(COUNT, 512, device=DEVICE) * size).long()]
        opt.zero_grad(set_to_none=True)
        error(ix).sum().backward()
        opt.step()
        if (step + 1) % 60 == 0:
            with torch.no_grad():
                err = error(valid)
                improved = err < loss_min
                for target, p in zip(best, params, strict=True):
                    target[improved] = p[improved]
                chosen[improved] = step + 1
                loss_min = torch.minimum(err, loss_min)
    best[0] *= mask

    def run(start, end):
        batch = []
        for i in range(start, end, 1024):
            u = z[i : min(end, i + 1024)].transpose(0, 1).reshape(1, -1, 48)
            batch.append(predict(best, u.expand(COUNT, -1, -1)))
        return torch.cat(batch, dim=1).cpu().numpy()

    val = run(a, b)
    test = run(b, len(day))
    # Common RMS budget for directional opinions, independent of the test set.
    scale = 0.06 / np.maximum(0.01, np.sqrt(np.mean(val[:, :, 0] ** 2, axis=1)))
    pred = test[:, :, 0] * scale[:, None]
    idx = np.arange(COUNT) // 20
    truth = raw["targets"][b:].T[idx]

    def corr(p, q):
        p = p - p.mean(1, keepdims=True)
        q = q - q.mean(1, keepdims=True)
        return (p * q).mean(1) / (p.std(1) * q.std(1)).clip(min=1e-9)

    def group(v):
        return v.reshape(6, 20).mean(1).tolist()

    matrix = np.corrcoef(pred)
    i, j = np.triu_indices(COUNT, 1)
    same = idx[i] == idx[j]
    upper = matrix[i, j]
    strong = (pred > 0.015).mean(0)
    weak = (pred < -0.015).mean(0)
    eigen = np.linalg.eigvalsh(matrix).clip(min=0)
    stats = {
        "rows": [a, b - a, len(day) - b],
        "split_rows": list(map(len, pools)),
        "selected": chosen.int().tolist(),
        "target_corr": group(corr(pred, truth)),
        "return5_corr": group(corr(pred, raw["y"][None, b:, 1])),
        "vol_corr": group(corr(test[:, :, 1], raw["y"][None, b:, 3])),
        "abs_corr": float(abs(upper).mean()),
        "within": float(abs(upper[same]).mean()),
        "across": float(abs(upper[~same]).mean()),
        "same_task_view": float(abs(upper[i // 4 == j // 4]).mean()),
        "high_corr": float((abs(upper) > 0.9).mean()),
        "effective_rank": float(eigen.sum() ** 2 / (eigen**2).sum()),
        "split_vote": float(((strong >= 0.25) & (weak >= 0.25)).mean()),
        "goal_matrix": np.corrcoef(pred.reshape(6, 20, -1).mean(1)).round(5).tolist(),
    }
    assert np.isfinite(matrix).all() and np.isfinite(test).all()
    w, bias, out, offset = [p.cpu().numpy() for p in best]
    packed = np.concatenate(
        [
            w.transpose(1, 0, 2).reshape(-1),
            bias.ravel(),
            out[:, :, 0].ravel(),
            out[:, :, 1].ravel(),
            offset[:, :, 1].ravel(),
            scale,
        ]
    )
    info = {
        "mean": mu.tolist(),
        "std": sd.tolist(),
        "input": x[b].tolist(),
        "check": np.stack([pred[:, 0], test[:, 0, 1]], 1).tolist(),
    }
    return stats, packed.astype("<f4"), info, matrix


def train(src, dest, code, seed):
    start = time.perf_counter()
    meta = json.loads((src / f"{code}.json").read_text("utf8"))
    with np.load(src / f"{code}.npz") as data:
        raw = dict(data)
    assert (
        meta["code"] == code
        and meta["macd"] == [24, 52, 9]
        and raw["targets"].shape == (meta["rows"], 6)
    )
    stats, packed, info, matrix = fit(raw, seed)
    packed.tofile(dest / f"{code}.bin")
    info.update(
        code=code,
        source=meta["source"],
        unit=meta["unit"],
        seed=seed,
        views=VIEWS,
        goals=GOALS,
    )
    (dest / f"{code}.json").write_text(json.dumps(info, separators=(",", ":")), "utf8")
    np.save(src / f"{code}.corr.npy", matrix)
    stats.update(
        seed=seed, device=DEVICE, seconds=round(time.perf_counter() - start, 3)
    )
    (dest / f"{code}.fit.json").write_text(json.dumps(stats, indent=2) + "\n", "utf8")
    print(
        code,
        stats["seconds"],
        stats["abs_corr"],
        stats["effective_rank"],
        stats["split_vote"],
        flush=True,
    )


if __name__ == "__main__":
    src, dest = map(Path, sys.argv[1:])
    dest.mkdir(parents=True)
    for i, c in enumerate(PLAN["products"]):
        train(src, dest, c, 91001 + i)
