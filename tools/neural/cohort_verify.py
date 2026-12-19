"""Verify an exported cohort replay independently of the simulator.

Uses the standard library alone. By default checks the in-repo exhibit.
A standalone export can be packaged with --zip after verification.
"""

import argparse
import json
import re
from collections import defaultdict
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HOME = Path(__file__).resolve().parents[2] / "docs/retail-cohorts"


class Links(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.links = set()
        self.ids = set()
        self.feed(path.read_text(encoding="utf8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        for key in ("src", "href"):
            if data.get(key):
                self.links.add(data[key])
        if "id" in data:
            assert data["id"] not in self.ids
            self.ids.add(data["id"])


def resources(folder):
    pages = {name: Links(folder / name) for name in ("index.html", "results.html")}
    js = (folder / "viewer.js").read_text(encoding="utf8")
    assert set(re.findall(r'\$\("([a-z0-9-]+)"\)', js)) <= pages["index.html"].ids
    files = set(pages)
    for page, parser in pages.items():
        for link in parser.links:
            name, _, anchor = link.partition("#")
            name = name or page
            assert (folder / name).is_file(), link
            if anchor:
                key = anchor.removeprefix("view-") if name == "index.html" else anchor
                assert key in pages[name].ids, link
            files.add(name)
    referenced = re.findall(
        r"\]\(([^()]+)\)", (folder / "results.md").read_text(encoding="utf8")
    )
    assert set(referenced) <= pages["results.html"].links, (
        "results.html needs regeneration"
    )
    return files


def check_ledger(ledger):
    # Apply each cumulative release and each signed fill to an independent
    # half-second ledger. Only the first bucket expires before bar close.
    due, trades = defaultdict(list), defaultdict(list)
    for t, k, side, qty in ledger["due"]:
        due[t].append((k, side, qty))
    for t, k, side, signed, px in ledger["events"]:
        trades[t].append((k, side, signed, px))
    assert set(due) | set(trades) <= set(range(120))
    remaining = [[0, 0] for _ in range(5)]
    issued = [[0, 0] for _ in range(5)]
    score = [[0] * 5 for _ in range(5)]
    assert len(ledger["remaining"]) == 120
    for t, actual in enumerate(ledger["remaining"]):
        for k, s, q in due[t]:
            assert q > issued[k][s]
            add = q - issued[k][s]
            remaining[k][s] += add
            score[k][0] += add
            issued[k][s] = q
        for k, s, signed, price in trades[t]:
            n = abs(signed)
            limit = ledger["limits"][k][s]
            sign = 1 - 2 * s
            assert 0 < n <= remaining[k][s] and sign * (price - limit) <= 0
            base = ledger["anchor"] if k < 2 else limit
            remaining[k][s] -= n
            score[k][1 if signed > 0 else 2] += n
            score[k][3] += sign * (base - price) * n
        for k, counts in enumerate(remaining):
            if t == 119 or (k == 0 and (t + 1) % ledger["window"] == 0):
                score[k][4] += sum(counts[s] * ledger["penalty"][k][s] for s in (0, 1))
                counts[:] = [0, 0]
        assert remaining == actual
    assert issued == ledger["goal"]
    assert score == ledger["scores"]


def check_decisions(groups, example):
    total = 0
    for i, (before, after) in enumerate(groups):
        assert before["after"] == after["closed"] and len(before["past"]) == 481
        for r in (before, after):
            case = r["case"]
            key = str(case["row"])
            donor = example["archive"][i][key]
            assert len(donor) == len(r["signature"]) == 360
            assert len(example["history"][i][key]) == 481
            distance = sum(
                (a - b) ** 2 for a, b in zip(r["signature"], donor, strict=True)
            )
            assert distance == case["search"]["macd2"]
            total += 1
    return total


def verify(folder):
    files = resources(folder)
    payload = (folder / "study.js").read_bytes()
    assert payload.startswith(b"window.cohort=")
    data = json.loads(payload.split(b"=", 1)[1])
    reports = {
        Path(f).stem: json.loads((folder / f).read_bytes())
        for f in files
        if f.endswith(".json")
    }
    sample = data["stability"]
    assert sample == reports["stability"]["sample"]
    assert len(sample["blocks"]) == 16
    for block in sample["blocks"]:
        assert (
            len(block["original"]) == len(block["mapped"]) == len(block["bars"]) == 30
        )
        assert all(len(series) == 30 for series in block["controls"].values())
        assert block["over"] == sum(
            row[4] >= sample["threshold"] for row in block["bars"]
        )
    assert set(data["probes"]) == set(data["sources"])
    assert (
        set(data["paths"]) == set(data["metrics"]) - {"real"} == set(data["settings"])
    )
    assert set(data["examples"]) == set(data["codes"])
    market = {}
    for key in ("study", "linked", "display", "quantile"):
        for run, entry in reports[key]["arms"]["private"].items():
            method = run.split("-", 1)[1]
            assert market.setdefault(method, entry["metrics"]) == entry["metrics"]
    assert {**market, "real": reports["study"]["real"]} == data["metrics"]
    bars = tasks = queries = minutes = 0
    for examples in data["paths"].values():
        assert set(examples) == set(data["codes"])
        for series in examples.values():
            assert len(series) == 480
            for j, (o, h, low, c, v) in enumerate(series):
                assert h >= max(o, c) and low <= min(o, c) and v >= 0
                assert not j or o == series[j - 1][3]
                bars += 1
    for example in data["examples"].values():
        assert set(example["forks"]) <= set(data["probes"])
        for arms in example["searches"].values():
            for values in arms.values():
                queries += check_decisions(values, example)
        for method, arms in example["forks"].items():
            assert len(arms["calendar"]) == len(arms["minutes"]) == 480
            if method == "quantile":
                pairs = sorted(
                    (s[3], m[1])
                    for s, m in zip(arms["calendar"], arms["minutes"], strict=True)
                )
                assert len(dict(pairs)) == len(set(pairs))
                assert all(a[1] <= b[1] for a, b in pairwise(pairs))
            for row in arms["minutes"]:
                assert len(row) == 16 and sum(row[3:7]) == sum(row[10:15])
                assert row[7] + row[8] == row[9] and row[7] == row[11] + row[-1]
                minutes += 1
            for name in ("idle", "buy", "sell"):
                branch = arms[name]
                queries += check_decisions(branch["decisions"], example)
                check_ledger(branch["ledger"])
                tasks += len(branch["ledger"]["scores"])
    print(
        folder,
        len(reports),
        "reports",
        bars,
        "bars",
        queries,
        "queries",
        tasks,
        "scores",
        minutes,
        "minute flows",
    )
    return files


def package(folder, path, files):
    assets = sorted(files | {"vendor/ECHARTS-LICENSE", "vendor/ECHARTS-NOTICE"})
    # Never glob the input directory. In particular, don't distribute the
    # raw per-session logs sitting next to an offline export.
    for name in assets:
        if (
            not (folder / name).resolve().is_relative_to(folder.resolve())
            or not (folder / name).is_file()
        ):
            raise ValueError("Use the standalone export from cohort_run.py page --dest")
    with ZipFile(path, "x", compression=ZIP_DEFLATED) as target:
        for name in assets:
            target.write(folder / name, name)
    with ZipFile(path) as bundle:
        assert bundle.testzip() is None and bundle.namelist() == assets
        assert all(bundle.read(n) == (folder / n).read_bytes() for n in assets)
    print(path, len(assets), "files", path.stat().st_size, "bytes")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Verification requires Python without -O.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=HOME)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    members = verify(args.folder)
    if args.zip:
        package(args.folder, args.zip, members)
