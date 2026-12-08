"""Compare autonomous worlds, matched interventions and 60-minute real windows."""

import gzip
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from macd_run import CODES, OUT, SIZES, save
from shape_compare import features, np, real, score, typical


def read(file):
    with gzip.open(file) as f:
        return json.load(f)


def key(j):
    if j["gain"] == 1:
        return "full_signal"
    if j["fixed"]:
        return (
            "fixed" + str(j["population"])
            if j["market_pct"] == 25
            else "pct" + str(j["market_pct"])
        )
    return "mixed" if j["mixed"] else "base"


def summarize(rows, reference):
    b = np.array([d["bars"] for d in rows])
    x = b.reshape(-1, b.shape[-1])
    result = score(features(x[:, :5].reshape(-1, 60, 5)), reference)
    result.update(
        worlds=len(rows),
        range=float((x[:, 1] - x[:, 2]).mean()),
        lots=float(x[:, 4].mean()),
        drift=float(abs(b[:, -1, 3] - b[:, 0, 0]).mean()),
        max_move=int(abs(b[:, -1, 3] - b[:, 0, 0]).max()),
    )
    if x.shape[1] > 5:
        sums = {
            k: sum(d["summary"][k] for d in rows)
            for k in ("market", "limit", "market_filled", "posted")
        }
        result.update(
            opportunities=float(x[:, 8].mean()),
            two_sides=float(x[:, 5].mean() / 30),
            spread=float(x[:, 6].sum() / x[:, 5].sum()),
            depth=float(x[:, 7].sum() / x[:, 5].sum() / 2),
            market_share=sums["market"] / (sums["limit"] + sums["market"]),
            market_fill=sums["market_filled"] / sums["market"],
            limit_rest=sums["posted"] / sums["limit"],
            forced=int(x[:, 12].sum()),
        )
    return result


def impact(pairs):
    metrics = []
    for idle, d in pairs:
        baseline, b = np.array(idle["bars"]), np.array(d["bars"])
        assert np.array_equal(b[:10], baseline[:10])
        sign = np.sign(d["job"]["whale"])
        diff = (b[:, 3] - baseline[:, 3]) * sign
        opening = (b[:, 10] - b[:, 11] - (baseline[:, 10] - baseline[:, 11])) * sign
        m = {
            "fill": sign * b[10:20, 9].sum(),
            "after_entry": diff[19],
            "after_pause": diff[59],
            "at70": diff[69],
            "unclosed70": int(b[:70, 9].sum() != 0),
            "last_fill": np.flatnonzero(b[:, 9])[-1] + 1,
            "after_hour": diff[129],
            "follow": opening[20:60].sum(),
            "flat": int(d["whale_position"] == 0),
            "pnl": d["whale_pnl"],
            "net": d["whale_pnl"] - 0.5 * abs(b[:, 9]).sum(),
            "active_delta": (
                b[20:60, 1] - b[20:60, 2] - baseline[20:60, 1] + baseline[20:60, 2]
            ).mean(),
            "forced": b[:, 12].sum(),
        }
        for start, end in [(20, 60), (70, 130)]:
            for name, item in [("idle", baseline), ("shock", b)]:
                m[name + str(start)] = (item[start:end, 1] - item[start:end, 2]).mean()
        metrics.append(m)
    result = {
        "count": len(metrics),
        "latest_exit": int(max(r["last_fill"] for r in metrics)),
    }
    for field in metrics[0]:
        v = np.array([r[field] for r in metrics])
        result[field] = {
            "mean": float(v.mean()),
            "median": float(np.median(v)),
            "positive": float((v > 0).mean()),
        }
    # Long and short share one counterfactual. Cluster the pair and
    # resample the same seed jointly across all five products.
    assert all(r["flat"] for r in metrics)
    pnl = np.array([r["net"] for r in metrics]).reshape(len(CODES), -1, 2)
    avg = pnl.mean(axis=(0, 2))
    rng = np.random.default_rng(90500)
    result["net_seed_interval"] = np.quantile(
        rng.choice(avg, (10000, len(avg))).mean(1), [0.025, 0.975]
    ).tolist()
    result["net_per_product"] = dict(
        zip(CODES, pnl.mean(axis=(1, 2)).tolist(), strict=True)
    )
    result["net_paired_positive"] = float((pnl.mean(2) > 0).mean())
    v = (
        np.array([r["active_delta"] for r in metrics])
        .reshape(len(CODES), -1, 2)
        .mean(axis=(0, 2))
    )
    result["range_interval"] = np.quantile(
        rng.choice(v, (10000, len(v))).mean(1), [0.025, 0.975]
    ).tolist()
    flat = [r["pnl"] for r in metrics if r["flat"]]
    result["closed"] = {
        "count": len(flat),
        "mean": float(np.mean(flat)) if flat else None,
        "win": float(np.mean(np.array(flat) > 0)) if flat else None,
    }
    return result


def chart(out):
    template = Path(__file__).with_name("shape_compare.html").read_text("utf8")
    template = re.sub(
        '<select id="model".*?</select>',
        '<select id="model" aria-label="旧版对照"><option value="v4">旧版 · 基础周期</option><option value="v4mixed">旧版 · 多周期</option></select>',
        template,
    )
    template = re.sub(
        '<select id="algo".*?</select>',
        '<select id="algo" aria-label="新版对照"><option value="mixed">新版 · 多周期</option>'
        + "".join(
            f'<option value="fixed{n}">固定频率 · {n:,} 户</option>' for n in SIZES
        )
        + "</select>",
        template,
    )
    names = {
        "real": "真实期货",
        "v4": "旧版 · 基础周期",
        "v4mixed": "旧版 · 多周期",
        "base": "MACD · 基础周期",
        "mixed": "MACD · 多周期",
        **{f"fixed{n}": f"MACD · {n:,} 户 · 固定频率" for n in SIZES},
    }
    template = re.sub(
        r"names=\{.*?\};",
        "names=" + json.dumps(names, ensure_ascii=False) + ";",
        template,
    )
    template = (
        template.replace('"v18_70"', '"base"')
        .replace(
            "切换品种仅影响真实期货和神经网络。", "固定频率按人数等比例增加决策机会。"
        )
        .replace("哪一幅更像真实期货？", "去掉盘口输入后，K 线有什么变化？")
    )
    (OUT / "compare.html").write_text(
        template.replace(
            "__SHAPES__", json.dumps(out, separators=(",", ":"), ensure_ascii=False)
        ),
        "utf8",
    )


def main(folder, old):
    ref, labels, _ = real(20260701, 20261030)
    reference = features(ref)
    groups = defaultdict(list)
    pairs = []
    samples = {}
    for code in CODES:
        ds = read(folder / f"{code}.json.gz")
        controls = {
            d["job"]["seed"]: d
            for d in ds
            if key(d["job"]) == "mixed" and not d["job"]["whale"]
        }
        local = defaultdict(list)
        for d in ds:
            j = d["job"]
            if j["whale"]:
                pairs.append((controls[j["seed"]], d))
            else:
                local[key(j)].append(d)
        for seed in range(86001, 86033):
            for m in read(old / f"{code}-{seed}.json.gz")["modes"]:
                if m["regime"] in ("base", "mixed"):
                    local["v4" if m["regime"] == "base" else "v4mixed"].append(
                        {
                            "job": {"seed": seed},
                            "bars": np.array(dict(m["market"])["idle"])[:, :5],
                        }
                    )
        ids = [i for i, s in enumerate(labels) if s.startswith(code.upper() + " ")]
        samples[code] = {
            "real": typical((ref[ids], [labels[i] for i in ids], None), reference[ids])
        }
        for k, rows in local.items():
            groups[k].extend(rows)
            if not k.startswith("pct") and k != "full_signal":
                x = np.array([a["bars"] for a in rows])[:, :, :5].reshape(-1, 60, 5)
                names = [
                    f"{code.upper()} · {a['job']['seed']} · #{i + 1}"
                    for a in rows
                    for i in range(8)
                ]
                samples[code][k] = typical((x, names, None), features(x))
    result = {
        "real_windows": len(ref),
        "markets": {k: summarize(v, reference) for k, v in groups.items()},
        "impact": impact(pairs),
    }
    save("results.json", result)
    chart(samples)
    for k, v in result["markets"].items():
        print(k, *[round(x, 3) for x in v.values()])
    print(result["impact"])


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
