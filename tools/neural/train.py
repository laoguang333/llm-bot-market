"""Train on one-step L1 flow proxies. PyTorch Python need only torch and numpy."""

import json
import math
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from build_release import windows_build_budget

if os.name == "nt":
    windows_build_budget()
os.environ["OPENBLAS_NUM_THREADS"] = "2"
import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

SEQ, H, K = 32, 24, 32
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"
torch.set_num_threads(4)


def transitions(data):
    _day, seg, bid, ask, bq, aq, last, vol = data.T
    valid = np.diff(seg) == 0
    dv = np.where(valid, np.diff(vol), 0)
    # Tick-rule fallback only for mid-point prints. Never infer an order ID.
    direction = np.sign(2 * last[1:] - bid[:-1] - ask[:-1])
    direction = np.where(
        direction == 0, np.where(last[1:] >= last[:-1], 1, -1), direction
    )
    trade = dv * direction
    x = np.stack(
        [
            np.log1p(bq),
            np.log1p(aq),
            (bq - aq) / (bq + aq),
            (ask - bid).clip(1, 10),
            (2 * last - bid - ask).clip(-4, 4),
            np.r_[0, np.sign(trade) * np.log1p(dv)],
            np.r_[0, np.where(valid, np.diff(bid + ask), 0)].clip(-8, 8),
        ],
        axis=1,
    )
    actions = [trade]
    label = np.sign(trade) * (1 + np.searchsorted([2, 9, 39], dv))
    for price, qty, sign in [(bid, bq, 1), (ask, aq, -1)]:
        shift = np.sign(np.diff(price)) * sign
        remaining = np.maximum(0, qty[:-1] - np.maximum(0, -trade * sign))
        delta = qty[1:] - remaining
        # Retraction removes the unexecuted part of the old quote. Improvement
        # is a new quote one step inside. No future absolute prices exported.
        kind = np.where(shift < 0, 3, np.where(shift > 0, 4, 1 + np.sign(delta)))
        actions.extend([np.where(shift == 0, delta, qty[1:]), shift])
        label = label * 5 + kind
    # Fixed 32-transition windows stay in a single session.
    starts = np.arange(0, len(data) - SEQ, SEQ)
    starts = starts[seg[starts] == seg[starts + SEQ]]
    return x, np.stack(actions, axis=1), label + 100, starts


class Net(nn.Module):
    def __init__(self, n):
        super().__init__()
        self.gru = nn.GRU(7, H, batch_first=True)
        self.readout = nn.Linear(H, n)
        # Independent output adaptations trained on disjoint blocks.
        self.adapters = nn.Parameter(torch.zeros(K, H, n))

    def forward(self, x, ids):
        h = self.gru(x)[0]
        return self.readout(h) + torch.bmm(h, self.adapters[ids])


def tensor(a, dtype=torch.float32):
    return torch.as_tensor(a, dtype=dtype, device=DEVICE)


@torch.no_grad()
def evaluate(net, x, y, labels, prior):
    total = correct = logloss = base = all_nll = baseline_hits = 0
    groups = tensor(np.sign(labels // 25 - 4) + 1, torch.long)
    mapping = F.one_hot(groups, 3).float()
    base_p = prior @ mapping
    for offset in range(0, len(x), 512):
        xb, yb = x[offset : offset + 512], y[offset : offset + 512]
        h = net.gru(xb)[0]
        logits = net.readout(h) + h @ net.adapters.mean(0)
        probs = logits.softmax(-1) @ mapping
        target = groups[yb]
        # Drop burn-in from scoring for every window.
        target = target[:, 8:].flatten()
        probs = probs[:, 8:].reshape(-1, 3)
        total += target.numel()
        correct += (probs.argmax(-1) == target).sum().item()
        baseline_hits += (target == base_p.argmax()).sum().item()
        logloss -= probs.gather(1, target[:, None]).clamp_min(1e-12).log().sum().item()
        base -= base_p[target].log().sum().item()
        all_nll += F.cross_entropy(
            logits[:, 8:].flatten(0, 1), yb[:, 8:].flatten(), reduction="sum"
        ).item()
    return {
        "n": total,
        "accuracy": correct / total,
        "nll": logloss / total,
        "prior_nll": base / total,
        "prior_accuracy": baseline_hits / total,
        "joint_nll": all_nll / total,
    }


def train(root, code, seed):
    start = time.perf_counter()
    rng = np.random.default_rng(seed)
    torch.manual_seed(seed)
    manifest = json.loads((root / f"{code}.json").read_text("utf8"))
    data = np.load(root / f"{code}.npy")
    x, actions, labels, starts = transitions(data)
    day = data[starts, 0]
    subsets = [
        starts[day < 20261001],
        starts[(day >= 20261001) & (day <= 20261016)],
        starts[day > 20261016],
    ]
    idx = [s[:, None] + np.arange(SEQ) for s in subsets]
    train_i = idx[0].ravel()
    mu = x[train_i].mean(0)
    sd = x[train_i].std(0).clip(0.01)
    z = ((x - mu) / sd).clip(-6, 6).astype("f")
    # All 225 categories remain scoreable, even when absent from training.
    codes = np.arange(225)
    n = len(codes)
    counts = np.bincount(labels[train_i], minlength=n)
    prior = tensor(counts / counts.sum())
    templates = []
    order = train_i[np.argsort(labels[train_i])]
    for bucket in np.split(order, counts.cumsum()[:-1]):
        select = rng.choice(bucket, min(len(bucket), 96), replace=False)
        templates.append(actions[select].tolist())
    ts = [(tensor(z[i]), tensor(labels[i], torch.long)) for i in idx]
    net = Net(n).to(DEVICE)
    opt = torch.optim.AdamW(net.parameters(), lr=0.006)
    train_x, train_y = ts[0]
    ids = torch.randperm(len(train_x), device=DEVICE) % K
    best = math.inf
    log = []
    for epoch in range(10):
        net.train()
        for ix in torch.randperm(len(train_x), device=DEVICE).split(512):
            pred = net(train_x[ix], ids[ix])
            loss = (
                F.cross_entropy(pred.flatten(0, 1), train_y[ix].flatten())
                + 0.15 * net.adapters.square().mean()
            )
            opt.zero_grad(set_to_none=True)
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 2)
            opt.step()
        net.eval()
        val = evaluate(net, *ts[1], codes, prior)
        log.append(val["joint_nll"])
        if log[-1] < best:
            best = log[-1]
            state = {k: v.detach().cpu().clone() for k, v in net.state_dict().items()}
    net.load_state_dict(state)
    test = evaluate(net, *ts[2], codes, prior)
    val = evaluate(net, *ts[1], codes, prior)
    # Runtime weights: a shared GRU, 32 private output matrices. The validation
    # metric above scores the mean logits; deployment samples a head by owner.
    # Compare CPU fp32 to Rust fp32. CUDA's fused recurrent kernels may use TF32.
    net.cpu()
    h0 = net.gru(torch.from_numpy(z[idx[1][0:1]]))[0][0, -1]
    golden = (net.readout(h0) + h0 @ net.adapters[0]).detach().cpu().tolist()
    depth = data[train_i, 4:6]
    volume = np.abs(actions[train_i, 0])
    model = dict(
        code=code,
        mean=mu.tolist(),
        sd=sd.tolist(),
        templates=templates,
        init_depth=int(np.median(depth)),
        scale=int(max(1, np.quantile(volume, 0.75))),
        bias=state["readout.bias"].tolist(),
        weights=state["readout.weight"].flatten().tolist(),
        adapters=state["adapters"].transpose(1, 2).contiguous().flatten().tolist(),
        golden_input=z[idx[1][0]].tolist(),
        golden=golden,
        **{
            k.split(".")[1]: v.flatten().tolist()
            for k, v in state.items()
            if k.startswith("gru.")
        },
    )
    # Store network floats as f32 (not 32 expanded JSON matrices).
    arrays = [
        "weight_ih_l0",
        "weight_hh_l0",
        "bias_ih_l0",
        "bias_hh_l0",
        "weights",
        "bias",
        "adapters",
    ]
    np.concatenate([np.asarray(model.pop(k), dtype="<f4") for k in arrays]).tofile(
        root / f"{code}.bin"
    )
    (root / f"{code}.model.json").write_text(
        json.dumps(model, separators=(",", ":")), "utf8"
    )
    stats = {
        "source": manifest,
        "seed": seed,
        "windows": list(map(len, idx)),
        "validation": val,
        "test": test,
        "validation_curve": log,
        "epoch": int(np.argmin(log)) + 1,
        "device": DEVICE,
        "torch": torch.__version__,
        "seconds": round(time.perf_counter() - start, 2),
        "scale": model["scale"],
        "depth": model["init_depth"],
    }
    (root / f"{code}.fit.json").write_text(json.dumps(stats, indent=2) + "\n", "utf8")
    print(code, stats["windows"], stats["epoch"], test, stats["seconds"], flush=True)


if __name__ == "__main__":
    print(DEVICE, torch.__version__, flush=True)
    for i, c in enumerate(["v", "l", "pp", "p", "bu"]):
        train(Path(sys.argv[1]), c, 62701 + i)
