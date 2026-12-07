"""Offline contextual bandit: private action tilt, not inferred historical positions."""

import json
import sys
from pathlib import Path

from train import DEVICE, SEQ, Net, np, tensor, torch, transitions

N = 4000


def personalize(root, code):
    stats = json.loads((root / f"{code}.fit.json").read_text("utf8"))
    seed = stats["seed"] + 100
    torch.manual_seed(seed)
    data = np.load(root / f"{code}.npy")
    data = data[data[:, 0] < 20261001]
    x, _, _, starts = transitions(data)
    desc = json.loads((root / f"{code}.model.json").read_text("utf8"))
    z = ((x - desc["mean"]) / desc["sd"]).clip(-6, 6)
    w = np.fromfile(root / f"{code}.bin", dtype="<f4")
    net = Net(225)
    offset = 0
    with torch.no_grad():
        for p in [
            *net.gru.parameters(),
            net.readout.weight,
            net.readout.bias,
            net.adapters,
        ]:
            a = torch.from_numpy(w[offset : offset + p.numel()])
            p.copy_(
                a.view(32, 225, 24).transpose(1, 2)
                if p is net.adapters
                else a.view_as(p)
            )
            offset += p.numel()
        assert offset == len(w)
        net.to(DEVICE).eval()
        # Use real training prefixes and future markouts strictly within a window.
        ids = starts[:, None] + np.arange(SEQ)
        f = tensor(z[ids])
        h = torch.cat([net.gru(chunk)[0][:, 8:16] for chunk in f.split(512)]).flatten(
            0, 1
        )
        i = ids[:, 8:16].ravel()
        mid = (data[:, 2] + data[:, 3]) / 2
        outcome = tensor(
            np.stack([mid[i + lag] - mid[i] for lag in [4, 8, 16]], axis=1)
        )
        spread = tensor(data[i, 3] - data[i, 2])
        imbalance = tensor(x[i, 2])
        pressure = tensor(np.sign(x[i, 5]))
    # One linear 3-way layer per account, trained vs a frozen public GRU.
    # Utility units are price steps per standardized clip, not currency P&L.
    theta = torch.zeros(N, 4, 3, device=DEVICE, requires_grad=True)
    risk = torch.linspace(0.05, 0.45, N, device=DEVICE)[
        torch.randperm(N, device=DEVICE)
    ]
    horizon = torch.randint(0, 3, (N,), device=DEVICE)
    side = tensor([-1, 0, 1])
    opt = torch.optim.Adam([theta], lr=0.025)
    heads = torch.arange(N, device=DEVICE) % 32
    for _ in range(160):
        ix = torch.randint(len(i), (N, 8), device=DEVICE)
        pos = 2 * torch.rand(N, 8, device=DEVICE) - 1
        features = torch.stack(
            (torch.ones_like(pos), pos, imbalance[ix], pressure[ix]), dim=-1
        )
        with torch.no_grad():
            base = net.readout(h[ix]) + torch.bmm(h[ix], net.adapters[heads])
            base = base.softmax(-1).view(N, 8, 9, 25).sum(-1)
            prior = torch.stack(
                [base[:, :, :4].sum(-1), base[:, :, 4], base[:, :, 5:].sum(-1)], dim=-1
            )
            log_prior = prior.clamp_min(1e-10).log()
            ret = outcome[ix, horizon[:, None]]
            reward = ret[:, :, None] * side - spread[ix][:, :, None] * side.abs() * 0.5
            reward -= risk[:, None, None] * (
                (pos[:, :, None] + side).square() - pos[:, :, None].square()
            )
        logp = (log_prior + torch.bmm(features, theta)).log_softmax(-1)
        objective = (logp.exp() * (reward - 3 * (logp - log_prior))).sum(-1).mean()
        opt.zero_grad(set_to_none=True)
        (-objective + 0.03 * theta.square().mean()).backward()
        opt.step()
    weights = theta.detach().cpu().numpy()
    weights.astype("<f4").tofile(root / f"{code}.private.bin")
    print(
        code,
        "long vs short change in buy-sell log odds",
        float(2 * (weights[:, 1, 2] - weights[:, 1, 0]).mean()),
        flush=True,
    )


if __name__ == "__main__":
    for code in ("v", "l", "pp", "p", "bu"):
        personalize(Path(sys.argv[1]), code)
