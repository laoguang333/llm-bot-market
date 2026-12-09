"""Train personal return-to-average / quiet / extension probabilities from two lines."""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_release import windows_build_budget

if os.name == "nt":
    windows_build_budget()
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

torch.set_num_threads(2)
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
PERIODS = (5, 10, 20, 40, 80, 125, 200, 320, 600, 1000)
HORIZONS = np.array([5, 15, 30])
WIDTHS = np.repeat([1, 4, 8, 16, 32, 64], [64, 16, 16, 16, 16, 16])
SPAN = WIDTHS.sum()
HIDDEN = 12
HEADS = 400


def cumulative(a):
    return np.r_[0, np.cumsum(a, dtype=np.int64)]


def lines(close, ix, period, recent=False):
    # Both channels are bin means. Even a one-minute move in the oldest bin counts.
    cp = cumulative(close)
    sma_sum = cp[1:] - cp[np.maximum(0, np.arange(1, len(cp)) - period)]
    mp = cumulative(sma_sum)
    end = ix[:, None] + 1 - np.r_[0, WIDTHS.cumsum()[:-1]]
    begin = end - WIDTHS
    anchor = sma_sum[ix] / period
    orient = np.sign(close[ix] * period - sma_sum[ix])
    x = np.stack(
        ((cp[end] - cp[begin]) / WIDTHS, (mp[end] - mp[begin]) / (WIDTHS * period)),
        axis=-1,
    )
    x -= anchor[:, None, None]
    x *= np.where(orient == 0, 1, orient)[:, None, None]
    if recent:
        x[:, 64:] = 0
    scale = np.sqrt((x * x).mean(axis=(1, 2), keepdims=True))
    x /= np.maximum(scale, 1e-9) + abs(x)
    return x.reshape(len(ix), -1).astype("f"), orient


def labels(close, ix, orient):
    # Signed displacement from today's price. The anchor never moves in the label.
    movement = (close[ix[:, None] + HORIZONS] - close[ix, None]) * orient[:, None]
    steps = cumulative(abs(np.diff(close, prepend=close[0])))
    noise = (steps[ix + 1] - steps[ix - 63]) / 64
    band = np.maximum(0.5, 0.5 * noise[:, None] * np.sqrt(HORIZONS))
    return (movement > band).astype("int64") - (movement < -band) + 1


def tensor(x):
    return torch.as_tensor(x, device=DEVICE)


def fit(x, y, n_train, n_val, seed):
    torch.manual_seed(seed)
    x, y = tensor(x), tensor(y)
    encoder = nn.Linear(x.shape[1], HIDDEN, device=DEVICE)
    prior = nn.Linear(HIDDEN, 9, device=DEVICE)
    optimizer = torch.optim.AdamW(
        [*encoder.parameters(), *prior.parameters()], lr=0.002
    )
    best_loss, best = float("inf"), None
    val = slice(n_train, n_train + n_val)
    for step in range(160):
        sample = torch.randint(n_train, (384,), device=DEVICE)
        logits = prior(encoder(x[sample]).tanh()).view(-1, 3)
        loss = F.cross_entropy(logits, y[sample].flatten())
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        if (step + 1) % 20 == 0:
            with torch.no_grad():
                loss = F.cross_entropy(
                    prior(encoder(x[val]).tanh()).view(-1, 3), y[val].flatten()
                ).item()
                if loss < best_loss:
                    best_loss = loss
                    best = [
                        p.detach().clone()
                        for p in (*encoder.parameters(), *prior.parameters())
                    ]
    ew, eb, pw, pb = best
    z = F.linear(x, ew, eb).tanh().detach()
    z = torch.cat((z, torch.ones_like(z[:, :1])), dim=1)
    horizon = torch.arange(HEADS, device=DEVICE) % 3
    shared = torch.cat((pw, pb[:, None]), 1).reshape(3, 3, HIDDEN + 1)[horizon]
    personal = nn.Parameter(shared.clone())
    optimizer = torch.optim.AdamW([personal], lr=0.004)
    for _ in range(60):
        idx = torch.randint(n_train, (HEADS, 24), device=DEVICE)
        logits = torch.bmm(z[idx], personal.transpose(1, 2))
        loss = F.cross_entropy(logits.flatten(0, 1), y[idx, horizon[:, None]].flatten())
        loss += 0.1 * (personal - shared).square().mean()
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
    test = torch.arange(n_train + n_val, len(x), device=DEVICE)
    member = torch.arange(len(test), device=DEVICE) % HEADS
    logits = (personal[member] * z[test, None]).sum(-1).detach()
    truth = y[test, horizon[member]]
    counts = F.one_hot(y[:n_train], 3).float().mean(0).clamp_min(1e-6)
    base = counts[horizon[member]]
    prob = logits.softmax(1)
    stats = {
        "logloss": F.cross_entropy(logits, truth).item(),
        "prior_logloss": F.nll_loss(base.log(), truth).item(),
        "accuracy": (prob.argmax(1) == truth).float().mean().item(),
        "max_probability": prob.max().item(),
    }
    return [v.detach().cpu().numpy() for v in (ew, eb, personal)], stats


def probabilities(weights, x, members):
    w, b, personal = weights
    z = np.tanh(x @ w.T + b)
    selected = personal[members]
    logits = (selected[:, :, :-1] * z[:, None, :]).sum(2) + selected[:, :, -1]
    p = np.exp(logits - logits.max(1, keepdims=True))
    return p / p.sum(1, keepdims=True)


def training_starts(close, day, segment):
    length = int(SPAN + max(PERIODS) - 1)
    ix = np.arange(length - 1, len(day))
    eligible = ix[(day[ix] < 20260101) & (segment[ix] == segment[ix - length + 1])]
    selected = eligible[np.linspace(0, len(eligible) - 1, 6).astype(int)[1:-1]]
    return [(close[t - length + 1 : t + 1] - close[t]).tolist() for t in selected]


def shocks(weights, period):
    n = SPAN + max(PERIODS) - 1
    t = np.arange(n + 180)
    flat = t * 0 + 10000
    paths = [
        flat,
        flat + (t >= n) * 5000,
        flat + np.maximum(0, t - n) * 100,
        flat + ((t % 2) * 2 - 1) * (t >= n) * 2000,
    ]
    peak = 0.0
    for path in paths:
        ix = t[n - 1 :]
        x, sign = lines(path, ix, period)
        mirrored, flip = lines(50000 - path * 2, ix, period)
        # Equal-price/MA rows have no buy/sell orientation in the live mapping.
        np.testing.assert_allclose(mirrored[sign != 0], x[sign != 0], atol=1e-6)
        assert np.array_equal(sign, -flip)
        members = np.arange(len(ix)) % HEADS
        p = probabilities(weights, x, members)
        assert np.isfinite(p).all() and np.allclose(p.sum(1), 1)
        peak = max(peak, float(p.max()))
    return peak


def train(src, dest, code, seed, short_control):
    with np.load(src / f"{code}.npz") as d:
        close, day, segment, session = (
            d[k] for k in ("close", "day", "segment", "session")
        )
        source = str(d["source"])
    needed = SPAN + max(PERIODS) - 1
    ix = np.arange(needed - 1, len(day) - max(HORIZONS))
    ix = ix[
        (segment[ix] == segment[ix - needed + 1])
        & (session[ix] == session[ix + max(HORIZONS)])
    ]
    splits = [
        ix[day[ix] < 20260101],
        ix[(day[ix] >= 20260101) & (day[ix] < 20260701)],
        ix[day[ix] >= 20260701],
    ]
    rng = np.random.default_rng(seed)
    train, val, test = [
        rng.choice(s, min(k, len(s)), replace=False)
        for s, k in zip(splits, (24000, 2400, 4800))
    ]
    rows = np.concatenate((train, val, test))
    first = splits[0][0]
    # Warm-start the online simulator with a training-era close history only.
    prefix = close[first - needed + 1 : first + 1]
    config = {
        "version": 1,
        "code": code,
        "periods": PERIODS,
        "widths": WIDTHS.tolist(),
        "hidden": HIDDEN,
        "heads": HEADS,
        "prefix": (prefix - prefix[-1]).tolist(),
        "other_starts": training_starts(close, day, segment),
        "checks": [],
    }
    report = {
        "source": source,
        "seed": seed,
        "eligible": [len(s) for s in splits],
        "used": [len(s) for s in (train, val, test)],
        "periods": {},
    }
    with (dest / f"{code}.bin").open("wb") as stream:
        for g, period in enumerate(PERIODS):
            x, orient = lines(close, rows, period)
            y = labels(close, rows, orient)
            weights, stats = fit(x, y, len(train), len(val), seed + g)
            for w in weights:
                stream.write(w.astype("<f4").tobytes())
            if short_control:
                short, _ = lines(close, rows, period, recent=True)
                _, stats["short64"] = fit(short, y, len(train), len(val), seed + g)
            sample = np.arange(len(test)) % HEADS
            pred = probabilities(weights, x[-len(test) :], sample)
            clipped, _ = lines(close, test, period, recent=True)
            stats["old_history_probability_delta"] = float(
                abs(pred - probabilities(weights, clipped, sample)).sum(1).mean() / 2
            )
            stats["shock_peak"] = shocks(weights, period)
            cx, sign = lines(prefix, np.array([len(prefix) - 1]), period)
            config["checks"].append(
                {
                    "head": g,
                    "sign": int(sign[0]),
                    "prob": probabilities(weights, cx, [g])[0].tolist(),
                }
            )
            report["periods"][period] = stats
    (dest / f"{code}.json").write_text(
        json.dumps(config, separators=(",", ":")), "utf8"
    )
    (dest / f"{code}.fit.json").write_text(json.dumps(report, indent=2) + "\n", "utf8")
    print(code, report["used"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    args.dest.mkdir(parents=True, exist_ok=True)
    for j, code in enumerate(("v", "l", "pp", "p", "bu")):
        train(args.data, args.dest, code, 94001 + 100 * j, short_control=True)
