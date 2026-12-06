"""Compare cash-out decisions under identical tournament rules, reversing mixed cohorts."""
import argparse
import csv
import json
import os
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean

from build_release import windows_build_budget
from study_beast_progression import EXE, ROOT


def run(spec):
    folder, seed, arm, source, exe = spec
    folder.mkdir(exist_ok=True, parents=True)
    percent = {"default": 100, "mixed": 50, "reverse": 50, "old": 0}[arm]
    config_lines = []
    for line in source.splitlines():
        if line.startswith("seed ="):
            line = f"seed = {seed}"
        elif line.startswith("policy_percent ="):
            line = f"policy_percent = {percent}\nmirror = {str(arm == 'reverse').lower()}"
        config_lines.append(line)
    path = folder / "scenario.toml"
    path.write_text("\n".join(config_lines) + "\n", encoding="utf-8")
    subprocess.run([exe, "--audit", path, "--out", folder], check=True)


def audit_events(folder):
    """Reprice every transfer using only original deposits, withdrawals and finishing order."""
    summary = json.loads((folder / "summary.json").read_bytes())
    rates = summary["config"]["championship"]["cashout"]["refund_percent"]
    late_start = summary["config"]["ticks"] * 7 // 8
    pending = {}
    stats = Counter()
    with (folder / "events.jsonl").open("rb") as f:
        for line in f:
            if b'"event":"open"' in line:
                e = json.loads(line)
                stakes = {account: entry["stake"] for account, entry in e["entries"]}
                assert len(stakes) == 8 and sum(stakes.values()) == e["stakes_cents"]
                pending[e["table"]] = (e["purse_cents"] + sum(stakes.values()), stakes, {}, [], e["tick"] >= late_start)
            elif b'"event":"withdraw"' in line:
                e = json.loads(line)
                _, stakes, refunds, _, late = pending[e["table"]]
                account = e["account"]
                assert account not in refunds and e["round"] in (2, 3)
                amount = stakes[account] * rates[e["round"] - 2] // 100
                assert e["refund_cents"] == amount
                refunds[account] = amount
                stats[f"round{e['round']}_withdrawals"] += 1
                if late:
                    stats["late_withdrawals"] += 1
                stats["refund_cents"] += amount
            elif b'"event":"award"' in line:
                e = json.loads(line)
                pot, stakes, refunds, awards, late = pending[e["table"]]
                account, rank = e["account"], e["rank"]
                assert rank == len(awards) + 1 and account in stakes and account not in awards
                refund = refunds.get(account, 0)
                assert stakes[account] == e["stake_cents"] and refund == e["previous_refund_cents"]
                awards.append(account)
                principal = stakes[awards[0]]
                shared = pot - sum(refunds.values()) - principal
                minor = [shared * pct // 100 for pct in (25, 15, 15, 0, 0, 0, 0)]
                cash = principal + shared - sum(minor) if rank == 1 else minor[rank - 2]
                assert cash == e["cash_cents"] and (rank != 1 or account not in refunds)
                if refund > 0 and e["permanent"]:
                    stats["paid_permanent_withdrawals"] += 1
                if rank <= 4:
                    stats["top4"] += 1
                    stats["paid_withdrawals"] += int(refund > 0)
                    if stakes[account] > 0:
                        stats["staked_top4"] += 1
                        if late:
                            stats["late_staked_top4"] += 1
                            stats["late_paid_withdrawals"] += int(refund > 0)
                if rank == 8:
                    del pending[e["table"]]
                    stats["tables"] += 1
                    if late:
                        stats["late_tables"] += 1
    ledger = summary["ledger"]
    assert not pending and stats["tables"] == ledger["tables"]
    assert stats["refund_cents"] == ledger.get("withdrawn_stakes", 0)
    assert stats["round2_withdrawals"] + stats["round3_withdrawals"] == ledger["retreats"]
    (folder / "cashout-audit.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    print(folder.name, dict(stats))


def report(root):
    totals, paired = [], []
    mixed = {}
    for folder in sorted(root.glob("*-*")):
        if not folder.is_dir():
            continue
        seed, arm = folder.name.split("-")
        summary = json.loads((folder / "summary.json").read_bytes())
        ledger = summary["ledger"]
        with (folder / "accounts.csv").open() as f:
            accounts = {int(a["account"]): a for a in csv.DictReader(f)}
        assert ledger["distributed_stakes"] == ledger["staked_cents"]
        assert ledger["minted_cash_cents"] == ledger["base_prizes"]
        assert ledger["audits"] == summary["config"]["ticks"] + 2
        refund = sum(int(a["cashout_cents"]) for a in accounts.values())
        assert refund == ledger.get("withdrawn_stakes", 0)
        assert sum(int(a["prize_cents"]) for a in accounts.values()) == ledger["distributed_stakes"] + ledger["base_prizes"]
        assert sum(int(a["bound_crowns"]) for a in accounts.values()) == ledger["tables"]
        late_start = summary["config"]["ticks"] * 7 // 8
        with (folder / "books.csv").open() as f:
            depth = [int(row["buy20_max_fee_cents"] or 0) > 0 for row in csv.DictReader(f)
                     if int(row["tick"]) >= late_start]
        totals.append(dict(
            seed=seed, arm=arm, tables=ledger["tables"], trades=summary["trades"],
            upgrades=summary["upgrades"], retreats=ledger["retreats"],
            withdrawals_per_100_semifinalists=25 * ledger["retreats"] / ledger["tables"],
            refund_yuan=refund / 100, staked_yuan=ledger["staked_cents"] / 100,
            late_book_snapshots=len(depth), late_books_with_20=sum(depth),
        ))
        if arm in ("mixed", "reverse"):
            mixed[seed, arm] = accounts
    for seed in sorted({s for s, _ in mixed}):
        if not all((seed, side) in mixed for side in ("mixed", "reverse")):
            continue
        a, b = (mixed[seed, side] for side in ("mixed", "reverse"))
        for goal in ("false", "true"):
            groups = {"new": [], "old": []}
            better = Counter()
            objective = "bound_crowns" if goal == "true" else "assets_cents"
            for account, left in a.items():
                right = b[account]
                assert left["plans_cashout"] != right["plans_cashout"]
                assert left["crown_seeker"] == right["crown_seeker"]
                if left["crown_seeker"] == goal:
                    for x in (left, right):
                        groups["new" if x["plans_cashout"] == "true" else "old"].append(x)
                    new, old = (left, right) if left["plans_cashout"] == "true" else (right, left)
                    margin = int(new[objective]) - int(old[objective])
                    better["new"] += margin > 0
                    better["old"] += margin < 0
            for bot, group in groups.items():
                starts = sum(int(x["starts"]) for x in group)
                crowns = sum(int(x["bound_crowns"]) for x in group)
                staked = sum(int(x["staked_cents"]) for x in group)
                paid = sum(int(x["prize_cents"]) for x in group)
                paired.append(dict(
                    seed=seed, crown_seeker=goal, bot=bot, accounts=len(group),
                    assets_yuan=mean(int(x["assets_cents"]) / 100 for x in group),
                    starts_per_account=starts / len(group), crowns_per_account=crowns / len(group),
                    crowns_per_100_starts=100 * crowns / starts,
                    paired_objective_win_percent=100 * better[bot] / len(group),
                    stakes_yuan_per_start=staked / (100 * starts),
                    arena_net_yuan_per_start=(paid - staked) / (100 * starts),
                ))
    for name, data in (("seasons", totals), ("paired-cohorts", paired)):
        if data:
            with (root / f"{name}.csv").open("w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=data[0])
                writer.writeheader()
                writer.writerows(data)
                print(f"{len(data)} rows in {name}.csv")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "runs/beast-cashout-v15")
    parser.add_argument("--seeds", type=int, nargs="+", default=[81101, 93101, 93102])
    arms = ["default", "mixed", "reverse", "old"]
    parser.add_argument("--arms", nargs="+", choices=arms, default=arms)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--refund-percent", type=int, nargs=2, metavar=("SEMI", "FINAL"))
    parser.add_argument("--exe", type=Path, help="reuse an existing release build")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--audit-events", type=Path, help="reconcile one season's public event log")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    budget = windows_build_budget() if os.name == "nt" else os.cpu_count() or 1
    if args.audit_events:
        audit_events(args.audit_events)
        return
    if not args.report_only:
        if args.exe is None:
            subprocess.run(["cargo", "build", "--release", "-p", "beast-market", "-j", str(budget)],
                           cwd=ROOT, check=True)
        source = (ROOT / "crates/beast-market/scenarios/v15.toml").read_text(encoding="utf-8")
        if args.refund_percent:
            source = "\n".join(f"refund_percent = {args.refund_percent}" if line.startswith("refund_percent =")
                              else line for line in source.splitlines()) + "\n"
        exe = args.exe.resolve() if args.exe else EXE
        jobs = [(args.out / f"{seed}-{arm}", seed, arm, source, exe)
                for seed in dict.fromkeys(args.seeds) for arm in dict.fromkeys(args.arms)]
        with ThreadPoolExecutor(min(budget, args.jobs)) as pool:
            list(pool.map(run, jobs))
    report(args.out)


if __name__ == "__main__":
    main()
