"""Compare historical plans with the network on exactly the same held-out L1 cases."""

import argparse
import json
import os
from pathlib import Path

import numpy as np
from historical import ROOT
from historical_report import DOC, write
from ladder_score import METRICS, paired_days, variables
from retrieval_book import (
    BOOK,
    CODES,
    DATA,
    SPLIT,
    digest,
    keys,
    project,
    search,
    windows_build_budget,
)


def exact_energy(y, choices):
    """Exact score of the uniform 8-point distribution, including self-pairs."""

    def norm(z):
        return np.sqrt((z * z).mean(-1))

    error = norm(choices - y[:, None]).mean(1)
    spread = sum(
        norm(choices[:, i : i + 1] - choices[:, :i]).sum(1)
        for i in range(1, choices.shape[1])
    )
    return error - spread / choices.shape[1] ** 2


def evaluate(head, data, row):
    keys0 = np.array(head["keys"], dtype="i4")
    days = np.array([case["day"] for case in head["cases"]])
    source = np.array([case["row"] for case in head["cases"]])
    assert np.array_equal(data["day"][source], days) and (days < SPLIT).all()
    hold = data["day"] >= SPLIT
    d = data["day"][hold]
    assert row["n"] == int(hold.sum()) and data["aligned"][hold].all()
    p = data["p"].astype("i8")
    assert np.array_equal(
        p[source], np.asarray([case["plan"]["raw"] for case in head["cases"]])
    )
    x = data["x"]

    def transform(ix):
        return keys(
            project(x[ix]), np.asarray(head["center"]), np.asarray(head["multiplier"])
        )

    assert np.array_equal(keys0, transform(source))
    ids, cost = search(
        transform(hold),
        keys0,
        days,
        np.array(head["centers"]),
        np.array(head["labels"]),
    )
    assert (np.diff(np.sort(days[ids], axis=1), axis=1) > 0).all()
    observed = variables(p[hold])
    scales = [np.maximum(np.log1p(z).std(0), 1e-5) for z in variables(p[~hold])]
    choices = variables(p[source[ids]])
    scores = np.column_stack(
        [
            exact_energy(np.log1p(y) / s, np.log1p(z) / s)
            for y, z, s in zip(observed, choices, scales, strict=True)
        ]
    )
    record = {
        "code": row["code"],
        "seconds": row["seconds"],
        "n": len(d),
        "cases": len(source),
        "dates": len(np.unique(days)),
        "median_distance2": float(np.median(cost)),
        "scores": {
            k: {m: row["scores"][k][m] for m in METRICS}
            for k in ("unconditional", "ladder")
        },
        "daily": {"ladder": row["daily"]["ladder"]},
    }
    record["scores"]["retrieval"] = dict(
        zip(METRICS, scores.mean(0).tolist(), strict=True)
    )
    record["daily"]["retrieval"] = {
        str(day): [int((d == day).sum()), *scores[d == day].sum(0).tolist()]
        for day in np.unique(d)
    }
    assert {i: v[0] for i, v in record["daily"]["ladder"].items()} == {
        i: v[0] for i, v in record["daily"]["retrieval"].items()
    }
    return record


def summary(rows):
    return {
        k: {m: float(np.mean([r["scores"][k][m] for r in rows])) for m in METRICS}
        for k in rows[0]["scores"]
    }


def main():
    if os.name == "nt":
        windows_build_budget()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=DATA)
    p.add_argument("--cases", type=Path, default=BOOK)
    p.add_argument("--codes", nargs="+", choices=CODES, default=CODES)
    p.add_argument("--dest", type=Path, default=DOC / "plans.json")
    a = p.parse_args()
    base = json.loads((ROOT / "docs/retail-ladder/plan-scores.json").read_text("utf8"))
    rows = []
    hashes = {}
    for code in a.codes:
        file = a.cases / f"{code}.json"
        hashes[code] = digest(file)
        model = json.loads(file.read_bytes())
        assert model["code"] == code and model["split"] == SPLIT
        for head in model["heads"]:
            seconds = head["seconds"]
            ref = next(
                r for r in base["rows"] if (r["code"], r["seconds"]) == (code, seconds)
            )
            with np.load(a.data / f"{code}-{seconds * 2}.npz") as data:
                row = evaluate(head, data, ref)
            print(
                code,
                seconds,
                [round(v["budget"], 4) for v in row["scores"].values()],
                flush=True,
            )
            rows.append(row)
        del model
    report = {
        "sha256": hashes,
        "summary": summary(rows),
        "clocks": {
            str(s): summary([r for r in rows if r["seconds"] == s])
            for s in (10, 60, 300, 1800)
        },
        "retrieval_minus_ladder_95": paired_days(rows, "ladder", "retrieval"),
        "rows": rows,
    }
    print(report["summary"], report["retrieval_minus_ladder_95"], flush=True)
    a.dest.parent.mkdir(parents=True, exist_ok=True)
    write(a.dest, report)


if __name__ == "__main__":
    main()
