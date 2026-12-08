"""Summarize matched experiments, within-state action changes and expert correlations."""

import json
import re
import sys
from pathlib import Path

from diverse_run import CODES, MODES, OUT, PANEL, save
from macd_report import impact, read, summarize
from shape_compare import features, np, real, typical


def group(rows, n, mode):
    return [
        d
        for d in rows
        if d["job"]["population"] == n and d["job"]["allocation"] == mode
    ]


def summary(rows, reference):
    inactive = rows[::3]
    assert all(d["job"]["whale"] == 0 for d in inactive)
    pairs = []
    net = []
    flow = []
    for idle, long, short in zip(inactive, rows[1::3], rows[2::3], strict=True):
        assert [d["job"]["whale"] for d in [long, short]] == [300, -300]
        assert idle["job"]["seed"] == long["job"]["seed"] == short["job"]["seed"]
        for d in (long, short):
            pairs.append((idle, d))
            delta = np.subtract(d["summary"]["goal_flow"], idle["summary"]["goal_flow"])
            flow.append(delta * np.sign(d["job"]["whale"]))
            net.append(d["whale_pnl"] - sum(abs(x[9]) for x in d["bars"]) * 0.5)
    decisions = sum(r["summary"]["decisions"] for r in inactive)
    result = {"idle": summarize(inactive, reference), "impact": impact(pairs)}
    if inactive[0]["job"]["allocation"] in ("diverse", "amplified"):
        result.update(
            changed=sum(r["summary"]["changed_actions"] for r in inactive) / decisions,
            probability_delta=sum(r["summary"]["probability_delta"] for r in inactive)
            / decisions,
            flow=np.mean(flow, axis=0).tolist(),
        )
    return result, np.array(net).reshape(len(CODES), -1, 2)


def comparison(diff):
    by_seed = diff.mean(axis=(0, 2))
    rng = np.random.default_rng(91500)
    interval = np.quantile(
        rng.choice(by_seed, (10000, len(by_seed))).mean(1), [0.025, 0.975]
    )
    return {"mean": float(diff.mean()), "seed_interval": interval.tolist()}


def chart(data, fit, result):
    template = Path(__file__).with_name("shape_compare.html").read_text("utf8")
    template = re.sub(
        '<select id="model".*?</select>',
        '<select id="size" aria-label="账户数"><option value="4000">4,000 户</option><option value="20000">20,000 户</option></select>',
        template,
    )
    template = re.sub(
        '<select id="algo".*?</select>',
        '<select id="gain" aria-label="分歧强度"><option value="diverse">个人意见 · 原始</option><option value="amplified">个人意见 · 4 倍分歧</option></select>',
        template,
    )
    names = {
        "real": "真实期货",
        "legacy": "v5 · 单一行情网络",
        "consensus": "v6 · 共享平均预测",
        "diverse": "v6 · 各自使用不同网络",
        "amplified": "v6 · 4 倍方向分歧",
    }
    template = re.sub(
        r"names=\{.*?\};",
        "names=" + json.dumps(names, ensure_ascii=False) + ";",
        template,
    )
    template = re.sub(
        r"const sources=.*?;",
        'const sources=["real","legacy","consensus",$("gain").value];',
        template,
    )
    template = template.replace(
        'data[$("code").value][key]', 'data[$("code").value][$("size").value][key]'
    )
    template = template.replace(
        "切换品种仅影响真实期货和神经网络。", "人数设置只改变三组模拟。"
    ).replace("哪一幅更像真实期货？", "散户意见不同，行情会怎样变化？")
    panel = Path(__file__).with_name("diverse_matrix.html").read_text("utf8")
    template = template.replace("</main>", panel + "</main>").replace(
        "function draw(){", "function draw(){\n renderMatrix();"
    )
    flow = {
        n: {mode: result[n][mode]["flow"] for mode in ["diverse", "amplified"]}
        for n in [4000, 20000]
    }
    template = template.replace("__FLOW__", json.dumps(flow))
    template = template.replace("__STATS__", json.dumps(fit, separators=(",", ":")))
    (OUT / "compare.html").write_text(
        template.replace(
            "__SHAPES__", json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        ),
        "utf8",
    )


def main(folder, stress):
    by_code = {
        code: read(folder / f"{code}.json.gz") + read(stress / f"{code}.json.gz")
        for code in CODES
    }
    fit = {
        code: json.loads((PANEL / f"{code}.fit.json").read_text("utf8"))
        for code in CODES
    }
    rows = [r for values in by_code.values() for r in values]
    assert len(rows) == 720
    ref, labels, _ = real(20260701, 20261030)
    reference = features(ref)
    result = {"worlds": len(rows), "reference": len(ref), "fit": {}}
    for name in [
        "abs_corr",
        "within",
        "across",
        "same_task_view",
        "high_corr",
        "effective_rank",
        "split_vote",
        "return5_corr",
        "target_corr",
        "goal_matrix",
    ]:
        result["fit"][name] = np.mean([v[name] for v in fit.values()], axis=0).tolist()
    for n in [4000, 20000]:
        table = {}
        pnl = {}
        for mode in [*MODES, "amplified"]:
            table[mode], pnl[mode] = summary(group(rows, n, mode), reference)
        for k in ["legacy", "consensus"]:
            table["diverse_minus_" + k] = comparison(pnl["diverse"] - pnl[k])
        table["amplified_minus_diverse"] = comparison(pnl["amplified"] - pnl["diverse"])
        result[n] = table
    save("results.json", result)
    samples = {}
    for code, worlds in by_code.items():
        ids = [i for i, s in enumerate(labels) if s.startswith(code.upper() + " ")]
        natural = typical((ref[ids], [labels[i] for i in ids], None), reference[ids])
        samples[code] = {}
        for n in [4000, 20000]:
            sets = {"real": natural}
            for mode in [*MODES, "amplified"]:
                paths = group(worlds, n, mode)[::3]
                x = np.array([p["bars"] for p in paths])[:, :, :5].reshape(-1, 60, 5)
                names = [
                    f"{code.upper()} · {p['job']['seed']} · #{k + 1}"
                    for p in paths
                    for k in range(8)
                ]
                sets[mode] = typical((x, names, None), features(x))
            samples[code][n] = sets
    chart(samples, fit, result)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
