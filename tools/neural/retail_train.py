"""Separate one-step quote encoder, multiscale forecasts and per-owner policies."""

import json
import sys
import time
import tomllib
from pathlib import Path

from train import DEVICE, F, nn, np, tensor, torch

PLAN = tomllib.loads(
    (Path(__file__).resolve().parents[2] / "docs/retail-v2-plan.toml").read_text("utf8")
)
N = 4000


def fit(x, y, day, tick=False):
    a, b = (
        np.searchsorted(day, [20260924, 20260929] if tick else [20260101, 20260701])
    ).tolist()
    x = tensor(x)
    y = tensor(y, torch.long if tick else torch.float32)
    mean = x[:a].mean(0)
    std = x[:a].std(0).clamp_min(0.05)
    z = ((x - mean) / std).clip(-5, 5)
    net = nn.Sequential(
        nn.Linear(x.shape[1], 12 if tick else 32),
        nn.Tanh(),
        nn.Linear(12 if tick else 32, 3 if tick else 4),
    ).to(DEVICE)
    opt = torch.optim.AdamW(net.parameters(), lr=0.007)

    def loss(out, label):
        if tick:
            return F.cross_entropy(out, label)
        return F.smooth_l1_loss(out[:, :3], label[:, :3]) + 2 * F.mse_loss(
            out[:, 3], label[:, 3]
        )

    best = 1e6
    curve = []
    for epoch in range(10):
        for idx in torch.randperm(a, device=DEVICE).split(4096):
            err = loss(net(z[idx]), y[idx])
            opt.zero_grad(set_to_none=True)
            err.backward()
            opt.step()
        with torch.no_grad():
            score = loss(net(z[a:b]), y[a:b]).item()
            curve.append(score)
            if score < best:
                best = score
                keep = {k: v.detach().clone() for k, v in net.state_dict().items()}
    net.load_state_dict(keep)
    with torch.no_grad():
        pred = net(z[b:])
        # Average original and reflected forecasts to remove level-independent
        # directional bias. Exactly the same transform is used in Rust.
        mirror = x[b:].clone()
        if tick:
            mirror[:, [0, 2]] *= -1
        else:
            mirror = mirror.view(len(mirror), 3, -1)
            width = mirror.size(2)
            mirror[:, :, [1, 2]] = mirror[:, :, [2, 1]]
            if width == 16:
                # v5: DIF, DEA and the histogram all reverse under reflection.
                mirror[:, :, [14, 15]] = mirror[:, :, [15, 14]]
                mirror[:, :, [10, 15]] *= -1
            if width == 15:
                mirror[:, :, [13, 14]] = mirror[:, :, [14, 13]]
            mirror[
                :, :, [i for i in [0, 3, 4, 6, 8, 11, 12, 13, 14] if i < width]
            ] *= -1
            mirror = mirror.flatten(1)
        reflected = net(((mirror - mean) / std).clip(-5, 5))
        if tick:
            pred = (pred + reflected.flip(1)) / 2
        else:
            reflected[:, :3] *= -1
            pred = (pred + reflected) / 2
        actual = y[b:]
        if tick:
            metrics = {
                "accuracy": (pred.argmax(1) == actual).float().mean().item(),
                "baseline": (actual == y[:a].bincount().argmax()).float().mean().item(),
            }
        else:
            corrs = [
                torch.corrcoef(torch.stack([p, t]))[0, 1].item()
                for p, t in zip(pred.T, actual.T)
            ]
            metrics = {
                "correlation": corrs,
                "rmse": (pred - actual).square().mean(0).sqrt().tolist(),
                "flat_rmse": (y[:a].mean(0) - actual).square().mean(0).sqrt().tolist(),
            }
        model = {
            "mean": mean.tolist(),
            "std": std.tolist(),
            "w": net[0].weight.flatten().tolist(),
            "bias": net[0].bias.tolist(),
            "out": net[2].weight.flatten().tolist(),
            "offset": net[2].bias.tolist(),
            "input": x[a].tolist(),
            "check": net(z[a]).tolist(),
        }
    return model, dict(
        counts=[a, b - a, len(day) - b],
        val=curve,
        epoch=1 + int(np.argmin(curve)),
        **metrics,
    )


def policies(bars, unit, loss_only):
    """Fit individual action logits to incremental risk-adjusted utilities.
    The realized move supervises the choice in training; live agents only
    get the historical forecast. No threshold forces liquidation here.
    """
    a = np.searchsorted(bars["day"], 20260101)
    y = tensor(bars["y"][:a])
    hist = tensor(bars["history"][:a])
    horizon = torch.randint(0, 3, (N, 1), device=DEVICE)
    risk = 0.04 + 0.45 * torch.rand(N, 1, device=DEVICE)
    aversion = torch.rand(N, 1, device=DEVICE)
    patience = 0.5 + torch.rand(N, 1, device=DEVICE)
    w = torch.zeros(N, 10, 3, device=DEVICE, requires_grad=True)
    opt = torch.optim.Adam([w], lr=0.045)
    action = tensor([-1, 0, 1])
    for _ in range(180):
        ix = torch.randint(a, (N, 16), device=DEVICE)
        holding = torch.randint(0, 3, (N, 16), device=DEVICE)
        pos = torch.randint(-3, 4, (N, 16), device=DEVICE).float() / 3
        profit = (pos.sign() * hist[ix, holding] / 4).clip(-2, 2)
        age = tensor([1 / 30, 5 / 30, 1.0])[holding]
        # Latent adverse excursion and recency are synthetic, not account labels.
        draw = (torch.rand_like(pos) - profit.clip(max=0)).clip(0, 2)
        cooldown = torch.rand_like(pos)
        realized = y[ix, horizon]
        vol = y[ix, 3]
        loss = (-profit).relu()
        gain = profit.relu()
        x = torch.stack(
            [
                torch.ones_like(pos),
                pos,
                pos * loss,
                pos * gain,
                pos * draw,
                pos * age,
                cooldown,
                realized,
                pos * vol,
                pos.abs(),
            ],
            dim=-1,
        )
        projected = pos[:, :, None] * 3 + action
        response = (
            aversion * (loss + draw)
            if loss_only
            else (aversion * loss + (1 - aversion) * gain + 0.12 * draw)
        )
        penalty = risk * (1 + response + 0.3 * age) * (0.35 + 0.85 * vol)
        score = (
            action * realized[:, :, None]
            - penalty[:, :, None]
            * (projected.square() - (3 * pos[:, :, None]).square())
            / 3
        )
        score -= action.abs() * (0.5 / unit + 0.6 * cooldown)[:, :, None]
        target = (score / patience[:, :, None]).softmax(-1)
        logits = torch.bmm(x, w)
        objective = (
            -(target * logits.log_softmax(-1)).sum(-1).mean()
            + 0.003 * w.square().mean()
        )
        opt.zero_grad(set_to_none=True)
        objective.backward()
        opt.step()
    return {
        "horizon": horizon.flatten().tolist(),
        "private": w.detach().cpu().flatten().tolist(),
    }


def train(src, dest, code, seed):
    start = time.perf_counter()
    torch.manual_seed(seed)
    manifest = json.loads((src / f"{code}.source.json").read_text("utf8"))
    ticks = np.load(src / f"{code}.tick.npz")
    bars = np.load(src / f"{code}.bars.npz")
    model = {"unit": manifest["unit"], "code": code}
    result = {
        "data": manifest,
        "seed": seed,
        "torch": torch.__version__,
        "device": DEVICE,
    }
    model["tick"], result["tick"] = fit(ticks["x"], ticks["y"], ticks["day"], True)
    for name, width in [("bars", 6), ("boll", 10), ("full", 15)]:
        x = bars["x"][:, :, :width].reshape(len(bars["x"]), -1)
        torch.manual_seed(seed)
        model[name], result[name] = fit(x, bars["y"], bars["day"])
    for suffix in ("loss.bin", "bin"):
        torch.manual_seed(seed + 100)
        p = policies(bars, manifest["unit"], suffix == "loss.bin")
        np.asarray(p["private"], dtype="<f4").tofile(dest / f"{code}.{suffix}")
    model["horizon"] = p["horizon"]
    (dest / f"{code}.json").write_text(json.dumps(model, separators=(",", ":")), "utf8")
    result["seconds"] = round(time.perf_counter() - start, 2)
    (dest / f"{code}.fit.json").write_text(json.dumps(result, indent=2) + "\n", "utf8")
    print(
        code,
        result["seconds"],
        [result[n]["correlation"] for n in ("bars", "boll", "full")],
        flush=True,
    )


if __name__ == "__main__":
    src, dest = map(Path, sys.argv[1:3])
    dest.mkdir(parents=True, exist_ok=True)
    for j, c in enumerate(PLAN["products"]):
        train(src, dest, c, 72001 + j)
