"""One conditional participation MLP per product. CPU/GPU via tools/neural/train.py."""

import json
import sys
import tomllib
from pathlib import Path

from train import DEVICE, nn, np, tensor, torch

ROOT = Path(__file__).resolve().parents[2]
PLAN = tomllib.loads((ROOT / "docs/retail-v3-plan.toml").read_text("utf8"))


def fit(index, source, dest):
    code = PLAN["products"][index]
    d = np.load(source / f"{code}.npz")
    a, b = np.searchsorted(
        d["day"], [PLAN["train_end"] + 1, PLAN["validation_end"] + 1]
    ).tolist()
    x, y = tensor(d["x"]), tensor(d["y"])
    seed = 7600 + index
    torch.manual_seed(seed)
    mean, std = x[:a].mean(0), x[:a].std(0)
    z = ((x - mean) / std).clamp(-5, 5)
    net = nn.Sequential(nn.Linear(6, 12), nn.Tanh(), nn.Linear(12, 1)).to(DEVICE)
    opt = torch.optim.AdamW(net.parameters(), lr=0.01)
    least = float("inf")
    for j in range(14):
        for ids in torch.randperm(a, device=DEVICE).split(4096):
            loss = (net(z[ids])[:, 0] - y[ids]).square().mean()
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
        with torch.no_grad():
            error = (net(z[a:b])[:, 0] - y[a:b]).square().mean().item()
            if error < least:
                least = error
                epoch = j + 1
                best = {k: w.detach().clone() for k, w in net.state_dict().items()}
    net.load_state_dict(best)
    with torch.no_grad():
        pred = net(z)[:, 0]

        def quantiles(v):
            return np.quantile(v.cpu().numpy(), (np.arange(256) + 0.5) / 256).tolist()

        def rmse(v):
            return (y[b:] - v[b:]).square().mean().sqrt().item()

        result = {
            "code": code,
            "seed": seed,
            "torch": torch.__version__,
            "epoch": epoch,
            "counts": [a, b - a, len(y) - b],
            "volume": PLAN["volume_scale"][index],
            "scale": PLAN["range_scale"][index],
            "training_level": float(d["level"]),
            "training_range": float(d["unit"]),
            "input_raw": x[b].tolist(),
            "network": {
                "mean": mean.tolist(),
                "std": std.tolist(),
                "w": net[0].weight.flatten().tolist(),
                "bias": net[0].bias.tolist(),
                "out": net[2].weight.flatten().tolist(),
                "offset": net[2].bias.tolist(),
                "input": x[b].tolist(),
                "check": [pred[b].item()],
            },
            "shocks": quantiles(y[:a] - pred[:a]),
            "iid": quantiles(y[:a]),
            "test": {
                "rmse": rmse(pred),
                "last": rmse(x[:, 0]),
                "mean5": rmse(x[:, 1]),
                "corr": float(
                    np.corrcoef(pred[b:].cpu().numpy(), y[b:].cpu().numpy())[0, 1]
                ),
            },
        }
    (dest / f"{code}.json").write_text(
        json.dumps(result, indent=2, allow_nan=False) + "\n", "utf8"
    )
    print(code, epoch, result["test"], flush=True)


if __name__ == "__main__":
    source, dest = map(Path, sys.argv[1:])
    dest.mkdir(parents=True, exist_ok=True)
    for index in range(len(PLAN["products"])):
        fit(index, source, dest)
