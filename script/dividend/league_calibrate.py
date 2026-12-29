"""Pre-admission market calibration. Pair effects only within each seed."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
from statistics import mean
import subprocess
import time


def measure(path):
    d = json.loads((path / 'summary.json').read_bytes())
    m = d['contest_metrics']
    groups = m['groups']
    stocks = m['stocks']
    public = {k: g['pnl']/g['start'] for k, g in groups.items() if k != 'D'}
    day = [mean(s['close_path'][i] for s in stocks)/100 for i in range(d['ticks']//1200)]
    total = sum(g['start'] for g in groups.values())
    return dict(private=groups['D']['count'], trades=d['trades'], close=day[-1], low=min(day),
                first=day[0], mean_close=mean(day), net=sum(g['pnl'] for g in groups.values())/total,
                private_pnl=groups['D']['pnl']/groups['D']['start'], private_cash=groups['D']['cash'],
                private_stock=sum(groups['D']['closing_shares'])/2_000_000,
                dividend=groups['D']['dividends'], fees=sum(g['fees'] for g in groups.values()),
                public=mean(public.values()), best=max(public.values()), winners=sum(v>0 for v in public.values()),
                two_sided=sum(s['two_sided'] for s in stocks)/sum(s['book_samples'] for s in stocks),
                spread=mean(s['mean_spread_cents'] for s in stocks),
                depth=mean(s['mean_thinner_depth'] for s in stocks),
                **{k:public[k] for k in sorted(public)})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('out', type=Path)
    p.add_argument('--seeds', nargs='+', type=int, default=[701, 702])
    p.add_argument('--ticks', type=int, default=12000)
    p.add_argument('--cases', nargs='+', default=['20','40','60','80','100','120','20:fixed','20:shuffle:58','20:shuffle:38:40'])
    p.add_argument('--jobs', type=int, default=18)
    p.add_argument('--exe', default='target/release/dividend-lab')
    a = p.parse_args()
    a.out.mkdir(parents=True)
    def run(pair):
        case, seed = pair
        parts = case.split(':')
        n, order, amp, center = parts + ['', 'shuffle', '38', '25'][len(parts):]
        path = a.out / f"{case.replace(':','-')}-{seed}"
        start = time.monotonic()
        with path.with_suffix('.log').open('wb') as log:
            subprocess.run([a.exe, '--league', '20', '--founders', n, '--league-order', order,
                            '--league-amplitude', amp, '--league-center', center, '--threads', '1',
                            '--ticks', str(a.ticks), '--seed', str(seed), '--out', str(path),
                            '--output', 'summary'], check=True, stdout=log, stderr=subprocess.STDOUT)
        return dict(case=case, seed=seed, ticks=a.ticks, seconds=round(time.monotonic()-start,3), **measure(path))
    start = time.monotonic()
    with ThreadPoolExecutor(a.jobs) as pool:
        rows = list(pool.map(run, [(c,s) for s in a.seeds for c in a.cases]))
    with (a.out/'calibration.csv').open('x', newline='', encoding='utf8') as file:
        writer=csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} games, {a.jobs} jobs in {time.monotonic()-start:.1f}s")
    for case in a.cases:
        print(case, {k:round(mean(row[k] for row in rows if row['case']==case),4)
                     for k in ['first','close','two_sided','spread','depth','net','best','winners']})


if __name__ == '__main__':
    main()
