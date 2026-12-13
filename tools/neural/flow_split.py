"""Follow-up on a fixed private arm. Measure indirect effects on untouched sellers."""

import argparse
from pathlib import Path

import numpy as np
from flow_report import REST, STAGES, archive, enrich, paired_interval, read
from flow_train import DOC, save
from resilience_report import verify_replay


def report(folder, reference):
    codes, seeds = STAGES["trial"]
    blocks, records, curves = [], [], []
    for code in codes:
        group = []
        for k, seed in enumerate(seeds):
            w = read(folder, "trial", code, "split", seed, k)
            original = read(reference, "trial", code, "private", seed, k)
            verify_replay(w, original)
            for new, old in zip(w["cases"], original["cases"], strict=True):
                assert new["desk"] == old["desk"] and new["no_loss"] == old["no_loss"]
            group.append(w)
        for name, first in [("low", 1), ("high", 6)]:
            event = enrich(group, first)
            paths = [w["cases"][first : first + 5] for w in group]
            a = np.array([[p["split"] for p in branches] for branches in paths])
            assert a.shape == (len(seeds), 5, 4, 20, 8)
            price = np.array([p[-1]["bars"] for p in paths])
            panel = np.array([p[-1]["desk"] for p in paths])
            assert np.array_equal(a[:, :, 0, :, 0], price[:, REST, 3])
            assert np.array_equal(a[:, :, 0, :, 1:3].sum(-1), panel[:, REST, 15])
            assert np.array_equal(a[:, :, 0, :, 5:7].sum(-1), panel[:, REST, 11])
            assert np.array_equal(a[:, :, 0, :, 7], panel[:, REST, 14])
            delta = a[:, :, 0] - a[:, :, 3]
            curves.append(
                np.stack(
                    [
                        delta[..., 7].cumsum(2),
                        (delta[..., 1] + delta[..., 2]).cumsum(2),
                        delta[..., 0],
                    ],
                    axis=-1,
                )
            )
            result = {"strong": event["strong"]}
            for branch, mode in enumerate(("on", "off", "long_off", "short_off")):
                z = a[:, :, branch]
                for j, key in enumerate(
                    (
                        "treated_loss",
                        "untouched_loss",
                        "treated_sell",
                        "untouched_sell",
                        "treated_guard",
                        "untouched_guard",
                        "covered_loss",
                    ),
                    1,
                ):
                    result[key + "_" + mode] = z[..., j].sum(2)
                result["lost_" + mode] = z[..., 1:3].sum((2, 3))
                result["sold_" + mode] = z[..., 3:5].sum((2, 3))
                result["untouched_late_" + mode] = z[:, :, 5:, 2].sum(2)
                result["end_" + mode] = z[:, :, -1, 0]
                result["half_" + mode] = (event["rise"] > 0) & (
                    2 * (price[:, REST[:, 0] - 1, 3] - z[..., 0].min(2))
                    >= event["rise"]
                )
            result["half_both_off"] = (event["rise"] > 0) & (
                2 * event["no_loss_dip"] >= event["rise"]
            )
            result["mid_on"] = event["mid_half"]
            result["deep_on"] = event["two_unit_dip"] & event["half_touch"]
            assert np.array_equal(result["half_on"], event["half_touch"])
            blocks.append(result)
            for i, seed in enumerate(seeds):
                for j in range(5):
                    records.append(
                        {
                            "code": code,
                            "seed": seed,
                            "size": name,
                            "wave": j + 1,
                            **{k: v[i, j].item() for k, v in result.items()},
                        }
                    )
    data = {k: np.vstack([b[k] for b in blocks]) for k in blocks[0]}
    out = {}
    for group, select in (
        ("all", np.ones_like(data["strong"])),
        ("breaks", data["strong"]),
    ):
        tab = out[group] = {}

        def difference(key, mode, select=select):
            x, y = data[key + "_on"].astype(int), data[key + "_" + mode].astype(int)
            return {
                "on": int(x[select].sum()),
                "off": int(y[select].sum()),
                **paired_interval(x - y, select, len(seeds)),
            }

        for key in (
            "treated_loss",
            "untouched_loss",
            "untouched_sell",
            "treated_sell",
            "treated_guard",
            "untouched_guard",
            "untouched_late",
            "end",
            "half",
        ):
            tab[key] = difference(key, "off")
        for mode in ("long_off", "short_off"):
            tab[mode] = {
                key: difference(key, mode)
                for key in ("lost", "sold", "covered_loss", "end", "half")
            }
        tab["both_off"] = difference("half", "both_off")
    # The same first-difference market appears on both sides of each contrast.
    # Keep products, sizes and waves grouped by seed in the pointwise bands.
    n = len(seeds)
    chosen = data["strong"].reshape(-1, n, 5)
    trace = np.concatenate(curves).reshape(-1, n, 5, 20, 3)
    sums = (trace * chosen[..., None, None]).sum((0, 2))
    counts = chosen.sum((0, 2))
    draws = np.random.default_rng(95688).integers(0, n, (5000, n))
    total = counts[draws].sum(1)
    boot = sums[draws].sum(1)[total > 0] / total[total > 0, None, None]
    out["trajectory"] = {
        "mean": (sums.sum(0) / counts.sum()).tolist(),
        "ci": np.quantile(boot, [0.025, 0.975], axis=0).tolist(),
    }
    assert np.isclose(
        out["trajectory"]["mean"][-1][0],
        out["breaks"]["short_off"]["covered_loss"]["mean"],
    )
    save(DOC / "split.json", out)
    archive("split-waves.json.gz", records)
    for name in ("half", "long_off", "short_off", "both_off"):
        print(name, out["breaks"][name])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("reference", type=Path)
    args = p.parse_args()
    report(args.folder, args.reference)
