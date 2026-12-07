//! Symmetric execution intervals constrain only the experimenter. All retail
//! accounts can trade at any price. Incomplete legs remain in the denominator.
use super::*;
use study::{Environment, Order};

#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub(super) struct Task {
    qty: i64,
    minutes: usize,
    hold: usize,
    band: i64,
    #[serde(default)]
    peg: bool,
    #[serde(default)]
    joint: bool,
    #[serde(default)]
    path: bool,
    #[serde(default)]
    flat: bool,
    #[serde(default = "normal_release")]
    release: usize,
}
fn normal_release() -> usize {
    100
}
impl Task {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            (1..=10000).contains(&self.qty.unsigned_abs())
                && (1..=60).contains(&self.minutes)
                && self.hold <= 90
                && (-1..=128).contains(&self.band)
                && (!self.peg || self.band == 0)
                && self.release <= 100
                && (!self.flat || (self.band == 0 && self.joint)),
            "invalid execution grid"
        );
        Ok(())
    }
}
#[derive(Serialize)]
struct Leg {
    lots: i64,
    passive: i64,
    span: i64,
    range: i64,
    quiet_range: i64,
    move_ticks: i64,
    impact: i64,
    cash: i64,
    first: i64,
    last: i64,
}
#[derive(Serialize)]
pub(super) struct Trip {
    entry: Leg,
    exit: Leg,
    residual: i64,
    round_span: i64,
    market_span: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    bars: Option<Vec<Bar>>,
}

fn range(bars: &[Bar]) -> i64 {
    bars.iter().map(|b| b.h).max().unwrap() - bars.iter().map(|b| b.l).min().unwrap()
}
fn trade_range(bars: &[Bar]) -> (i64, i64) {
    let fills = bars
        .iter()
        .map(|b| b.trace.as_ref().unwrap())
        .filter(|r| r.max_fill > 0);
    let bottom = fills.clone().map(|r| r.min_fill).min().unwrap_or(0);
    let top = fills.map(|r| r.max_fill).max().unwrap_or(0);
    (bottom, top)
}
struct Window<'a> {
    env: &'a Environment<'a>,
    task: Task,
    unit: i64,
    anchor: i64,
}
impl Window<'_> {
    fn leg(&self, w: &mut World, amount: i64, quiet: &[Bar]) -> Leg {
        let task = self.task;
        let n = w.history.len();
        let origin = w.a[0].pos;
        let ledger = w.a[0].ledger;
        let start = w.book.last;
        let reference = if task.joint { self.anchor } else { start };
        let (lo, hi) = if task.band < 0 {
            (1, 2 * START)
        } else {
            (
                reference - task.band * self.unit,
                reference + task.band * self.unit,
            )
        };
        for elapsed in 0..task.minutes {
            let order = if task.peg {
                Order::Peg {
                    goal: origin + amount,
                    price: reference,
                }
            } else {
                Order::Band {
                    origin,
                    amount,
                    elapsed,
                    minutes: task.minutes,
                    lo,
                    hi,
                    release: task.release,
                }
            };
            self.env.step(w, order);
        }
        if w.a[0].order != 0 {
            w.book.cancel(std::mem::take(&mut w.a[0].order));
        }
        let bars = &w.history[n..];
        let (first, last) = trade_range(bars);
        let signed = w.a[0].pos - origin;
        assert_eq!(bars.iter().map(|b| b.whale).sum::<i64>(), signed);
        assert!(signed.abs() <= amount.abs() && signed * amount >= 0);
        assert!(signed == 0 || (lo <= first && last <= hi));
        let passive = bars.iter().map(|b| b.trace.as_ref().unwrap().passive).sum();
        Leg {
            lots: signed.abs(),
            passive,
            span: last - first,
            range: range(bars),
            quiet_range: range(quiet),
            move_ticks: (w.book.last - start) * amount.signum(),
            impact: (w.book.last - quiet.last().unwrap().c) * amount.signum(),
            cash: w.a[0].ledger - ledger,
            first,
            last,
        }
    }
}
pub(super) fn batch(env: &Environment, base: &World, grid: &[Task], unit: i64) -> Vec<Trip> {
    let mut quiet = base.branch();
    let n = base.history.len();
    for _ in 0..grid.iter().map(|t| t.minutes).max().unwrap() {
        env.step(&mut quiet, Order::Sweep(0));
    }
    let mut results = vec![];
    let flat = grid.iter().any(|task| task.flat).then(|| {
        let mut w = base.branch();
        let price = w.book.last;
        let cancel: Vec<_> = w
            .book
            .resting_orders()
            .filter(|o| o.price != price)
            .map(|o| o.id)
            .collect();
        for id in cancel {
            w.book.cancel(id);
        }
        w.fixed_price = Some(price);
        w.audit();
        let mut quiet = w.branch();
        for _ in 0..grid
            .iter()
            .filter(|t| t.flat)
            .map(|t| t.minutes)
            .max()
            .unwrap()
        {
            env.step(&mut quiet, Order::Sweep(0));
        }
        (w, quiet)
    });
    for &task in grid {
        let (mut w, reference) = if task.flat {
            let (start, control) = flat.as_ref().unwrap();
            (start.branch(), control)
        } else {
            (base.branch(), &quiet)
        };
        let phase = Window {
            env,
            task,
            unit,
            anchor: w.book.last,
        };
        let entry = phase.leg(&mut w, task.qty, &reference.history[n..n + task.minutes]);
        for _ in 0..task.hold {
            env.step(&mut w, Order::Sweep(0));
            assert_eq!(w.history.last().unwrap().whale, 0);
        }
        // The exit control shares the actual opening trades and holding period.
        let mut hold = w.branch();
        let split = w.history.len();
        for _ in 0..task.minutes {
            env.step(&mut hold, Order::Sweep(0));
        }
        let closing = -w.a[0].pos;
        let exit = phase.leg(&mut w, closing, &hold.history[split..]);
        w.audit();
        let residual = w.a[0].pos.abs();
        assert_eq!(entry.lots - exit.lots, residual);
        assert_eq!(entry.cash + exit.cash, w.a[0].ledger);
        let (low, high) = trade_range(&w.history[n..]);
        let market_span = range(&w.history[n..]);
        if task.flat {
            assert_eq!(market_span, 0);
        }
        results.push(Trip {
            entry,
            exit,
            residual,
            round_span: high - low,
            market_span,
            bars: task.path.then(|| w.history.split_off(n)),
        });
    }
    results
}
