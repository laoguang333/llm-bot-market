//! Single-stock, paired execution experiments. One JSON job per line on stdin.
//! Each owner can have one quote. Settlement is synchronous, with no credit.
use anyhow::{ensure, Result};
use bot_api::{Side, Side::*, Tick};
use market::{
    account::{Account, Mail},
    book::{Resting, StockMarket},
};
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize};
use std::io::{self, BufRead};

#[path = "liquidity/agents.rs"]
mod agents;
use agents::{Intent, Person};

const FLOAT: i64 = 10_000_000;
const CASH: i64 = 5_000_000_000;
const N: usize = 4000;
const WARM: Tick = 500;
const AFTER: Tick = 500;
const START: i64 = 1000;

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Policy {
    Idle,
    Fixed,
    Passive,
    Pace,
    Sweep,
    Pulse,
    Reverse,
    Adaptive,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Job {
    seed: u64,
    side: Side,
    policy: Policy,
    percent: i64,
    ticks: Tick,
    half_width: i64,
    #[serde(default)]
    shock: i64,
    #[serde(default = "normal_size")]
    size_pct: i64,
    #[serde(default)]
    extra_cash: bool,
    /// Some resets the entire book at arrival. -1 is the matched free-price arm.
    #[serde(default)]
    collar: Option<i64>,
    #[serde(default)]
    delay: Tick,
    #[serde(default)]
    clip: Option<i64>,
    #[serde(default)]
    trace: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    candles: bool,
}

fn normal_size() -> i64 {
    100
}

struct World {
    book: StockMarket,
    bounds: Option<(i64, i64)>,
    owners: Vec<Account>,
    people: Vec<Person>,
    live: Vec<u64>,
    serial: u64,
    fees: i64,
    tick: Tick,
}

impl World {
    fn new(sold: i64, budget: i64, rng: &mut impl Rng) -> Self {
        let mut owners = Vec::new();
        let mut people = Vec::new();
        let retail = FLOAT - sold;
        for i in 0..=N {
            let (cash, shares) = if i == 0 {
                (budget, sold)
            } else {
                (
                    10_000_000_000 / N as i64,
                    retail / N as i64 + i64::from(i as i64 <= retail % N as i64),
                )
            };
            owners.push(Account::new(
                i,
                String::new(),
                String::new(),
                String::new(),
                cash,
                vec![shares],
            ));
            people.push(Person::new(i, rng));
        }
        Self {
            book: StockMarket::new(START, 20),
            bounds: None,
            owners,
            people,
            live: vec![0; N + 1],
            serial: 0,
            fees: 0,
            tick: 0,
        }
    }

    fn cancel(&mut self, i: usize) {
        let id = std::mem::take(&mut self.live[i]);
        if id != 0 {
            self.book.cancel(id);
        }
    }

    fn settle(&mut self, i: usize, mail: Mail) {
        let a = &mut self.owners[i];
        self.people[i].fill(a.shares[0], mail);
        a.cash += mail.cash_effect();
        a.shares[0] += mail.share_effect();
        self.fees += mail.fee;
        assert!(a.cash >= 0 && a.shares[0] >= 0);
    }

    // Cancel first, so the whole wallet is available. One order per owner
    // makes its collateral unavailable to any competing order until cancelled.
    fn send(&mut self, i: usize, intent: Intent) {
        debug_assert_eq!(self.live[i], 0);
        let Intent {
            side,
            mut price,
            qty,
            rest,
        } = intent;
        // Never worsen a limit to make it eligible. A bid below the floor or
        // ask above the ceiling cannot trade. More aggressive quotes can improve.
        if let Some((lo, hi)) = self.bounds {
            match side {
                Buy if price < lo => return,
                Sell if price > hi => return,
                _ => price = price.clamp(lo, hi),
            }
        }
        let mut left = qty.min(match side {
            Buy => self.owners[i].cash / (price + (price * 2 + 9999) / 10000),
            Sell => self.owners[i].shares[0],
        });
        if left <= 0 {
            return;
        }
        let fills = self
            .book
            .take(side, Some(price), left, i as u32, self.tick, &mut |_, q| q);
        for f in fills {
            let fee = (f.price * f.qty * 2 + 9999) / 10000;
            let mail = Mail {
                order_id: f.id,
                stock: 0,
                side,
                price: f.price,
                qty: f.qty,
                fee,
                tick: self.tick,
                reserve_per_share: 0,
            };
            self.settle(i, mail);
            self.settle(
                f.account as usize,
                Mail {
                    side: f.side,
                    ..mail
                },
            );
            left -= f.qty;
        }
        if rest && left > 0 {
            self.serial += 1;
            self.live[i] = self.serial;
            self.book.add(Resting {
                id: self.serial,
                account: i as u32,
                side,
                price,
                qty: left,
                reserve_per_share: 0,
            });
        }
    }

    fn audit(&self) {
        assert_eq!(
            self.owners.iter().map(|a| a.cash).sum::<i64>() + self.fees,
            self.owners[0].initial_cash + 10_000_000_000
        );
        assert_eq!(self.owners.iter().map(|a| a.shares[0]).sum::<i64>(), FLOAT);
    }
}

#[derive(Serialize, Debug)]
struct Outcome {
    #[serde(flatten)]
    job: Job,
    arrival: i64,
    close: i64,
    after: i64,
    low: i64,
    high: i64,
    path: i64,
    rv_pct: f64,
    net: i64,
    gross: i64,
    turnover: i64,
    counterparties: usize,
    cash_cents: i64,
    finished: Option<Tick>,
    first_price: Option<i64>,
    last_price: Option<i64>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    series: Vec<(Tick, i64, i64)>,
    /// Tick OHLCV including previous close, only over the execution window.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    bars: Vec<[i64; 5]>,
}

fn run(job: Job) -> Result<Outcome> {
    ensure!(
        (1..=50).contains(&job.percent)
            && (1..=20000).contains(&job.ticks)
            && (0..=500).contains(&job.half_width)
            && (0..=100).contains(&job.shock)
            && (10..=400).contains(&job.size_pct)
            && job.collar.is_none_or(|w| (-1..=500).contains(&w))
            && job.delay < job.ticks
            && job
                .clip
                .is_none_or(|q| job.policy == Policy::Fixed && (1..=FLOAT).contains(&q))
            && (job.policy != Policy::Fixed || job.half_width == 0),
        "invalid job: {job:?}"
    );
    let mut rng = ChaCha8Rng::seed_from_u64(job.seed);
    let goal = FLOAT * job.percent / 100;
    let sign = if job.side == Buy { 1 } else { -1 };
    let initial = if job.side == Sell { goal } else { 0 };
    let budget = if job.extra_cash { 8_000_000_000 } else { CASH };
    let mut w = World::new(initial, budget, &mut rng);
    let mut result = Outcome {
        job,
        arrival: 0,
        close: 0,
        after: 0,
        low: i64::MAX,
        high: 0,
        path: 0,
        rv_pct: 0.0,
        net: 0,
        gross: 0,
        turnover: 0,
        counterparties: 0,
        cash_cents: 0,
        finished: None,
        first_price: None,
        last_price: None,
        series: vec![],
        bars: vec![],
    };
    let mut seen = vec![false; N + 1];
    let mut previous = START;
    let mut mood = 0;
    let mut clip_end = 0;
    let mut history = [START; 50];
    let end = WARM + job.ticks;
    for t in 0..end + AFTER {
        w.tick = t;
        w.book.advance_to(t);
        let lag = history[t as usize % 50];
        history[t as usize % 50] = w.book.last;
        if t == WARM {
            w.audit();
            previous = w.book.last;
            result.arrival = previous;
            if let Some(width) = job.collar {
                for i in 0..=N {
                    w.cancel(i);
                }
                if width >= 0 {
                    w.bounds = Some(((previous - width).max(1), previous + width));
                }
            }
            result.low = previous;
            result.high = previous;
            if job.trace {
                result.series.push((0, previous, 0));
            }
        }
        if t == end {
            w.cancel(0);
            w.bounds = None;
            result.cash_cents = sign * (budget - w.owners[0].cash);
            result.close = w.book.last;
            w.audit();
        }
        if (WARM + job.delay..end).contains(&t) && !(job.policy == Policy::Fixed && w.live[0] != 0)
        {
            w.cancel(0);
            if result.finished.is_none() {
                if let Some(mut order) =
                    job.order(t - WARM, goal, result.net, result.arrival, &w.book)
                {
                    if let Some(clip) = job.clip {
                        order.qty = order.qty.min(clip);
                        clip_end = result.net + order.qty;
                    }
                    w.send(0, order);
                }
            }
        }
        // Consume identical independent inputs in all arms, even on no-ops.
        if t % 100 == 0 {
            let draw = rng.gen_range(-100..=100i64);
            if t >= WARM {
                mood = draw * job.shock / 100;
            }
        }
        for _ in 0..32 {
            let i = rng.gen_range(1..=N);
            let draw = rng.gen::<u64>();
            w.cancel(i);
            let order = w.people[i].quote(&w.owners[i], w.book.mark, lag, t, mood, draw);
            if let Some(mut order) = order {
                order.qty = order.qty * job.size_pct / 100;
                w.send(i, order);
            }
        }
        if (WARM..end).contains(&t) {
            if job.candles {
                let mut bar = [previous, previous, previous, w.book.last, 0];
                for f in &w.book.tape {
                    bar[1] = bar[1].max(f.price);
                    bar[2] = bar[2].min(f.price);
                    bar[4] += f.qty;
                }
                result.bars.push(bar);
            }
            for f in &w.book.tape {
                if let Some((lo, hi)) = w.bounds {
                    assert!((lo..=hi).contains(&f.price));
                }
                result.turnover += f.qty;
                result.low = result.low.min(f.price);
                result.high = result.high.max(f.price);
                if f.taker == 0 || f.maker == 0 {
                    assert!((f.price - result.arrival).abs() <= job.half_width);
                    result.first_price.get_or_insert(f.price);
                    result.last_price = Some(f.price);
                    result.gross += f.qty;
                    seen[(f.taker + f.maker) as usize] = true;
                }
            }
            result.net = sign * (w.owners[0].shares[0] - initial);
            // A fully consumed clip loses queue priority. Re-enter only next tick.
            if job.clip.is_some() && result.net == clip_end {
                w.cancel(0);
            }
            assert!((0..=goal).contains(&result.net));
            if result.net == goal {
                result.finished.get_or_insert(t - WARM + 1);
            }
            result.path += (w.book.last - previous).abs();
            result.rv_pct += (w.book.last as f64 / previous as f64).ln().powi(2);
            previous = w.book.last;
        }
        if job.trace
            && t >= WARM
            && ((t + 1 - WARM).is_multiple_of(10) || t + 1 == end || t + 1 == end + AFTER)
        {
            result.series.push((t + 1 - WARM, w.book.last, result.net));
        }
        w.book.tape.clear();
    }
    w.audit();
    result.counterparties = seen.iter().filter(|&&x| x).count();
    result.rv_pct = result.rv_pct.sqrt() * 100.0;
    result.after = w.book.last;
    Ok(result)
}

fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let job = serde_json::from_str(&line?)?;
        println!("{}", serde_json::to_string(&run(job)?)?);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> Job {
        Job {
            seed: 51,
            side: Buy,
            policy: Policy::Sweep,
            percent: 1,
            ticks: 300,
            half_width: 100,
            shock: 0,
            size_pct: 100,
            extra_cash: false,
            collar: None,
            delay: 0,
            clip: None,
            trace: false,
            candles: false,
        }
    }

    #[test]
    fn recording_ohlcv_preserves_the_market() {
        let mut recorded = run(Job {
            candles: true,
            ..sample()
        })
        .unwrap();
        let bars = std::mem::take(&mut recorded.bars);
        assert_eq!(bars.len(), sample().ticks as usize);
        assert_eq!(bars[0][0], recorded.arrival);
        assert!(bars.windows(2).all(|b| b[0][3] == b[1][0]));
        assert_eq!(bars.last().unwrap()[3], recorded.close);
        assert_eq!(bars.iter().map(|b| b[4]).sum::<i64>(), recorded.turnover);
        assert_eq!(bars.iter().map(|b| b[1]).max(), Some(recorded.high));
        assert_eq!(bars.iter().map(|b| b[2]).min(), Some(recorded.low));
        recorded.job.candles = false;
        assert_eq!(
            serde_json::to_value(recorded).unwrap(),
            serde_json::to_value(run(sample()).unwrap()).unwrap()
        );
    }

    #[test]
    fn fifo_partial_fill_cancel_and_both_wallets() {
        let mut w = World::new(0, CASH, &mut ChaCha8Rng::seed_from_u64(11));
        for (i, price) in [(1, 1001), (2, 1000), (3, 1000)] {
            w.send(
                i,
                Intent {
                    side: Sell,
                    price,
                    qty: 100,
                    rest: true,
                },
            );
        }
        w.send(
            0,
            Intent {
                side: Buy,
                price: 1001,
                qty: 120,
                rest: false,
            },
        );
        assert_eq!(w.owners[0].cash, CASH - 120_024);
        assert_eq!(w.owners[2].cash, w.owners[2].initial_cash + 99_980);
        assert_eq!(w.owners[3].shares[0], 2480);
        assert_eq!(w.owners[1].shares[0], 2500);
        assert_eq!(w.owners[0].shares[0], 120);
        w.cancel(3);
        assert_eq!(w.book.best(Sell), Some(1001));
        w.audit();
    }

    #[test]
    fn common_start_replay_bounds_and_no_trading_after_deadline() {
        for side in [Buy, Sell] {
            let job = Job {
                side,
                trace: true,
                ..sample()
            };
            let idle = run(Job {
                policy: Policy::Idle,
                ..job
            })
            .unwrap();
            assert_eq!((idle.net, idle.gross, idle.cash_cents), (0, 0, 0));
            let a = run(job).unwrap();
            assert_eq!(a.arrival, idle.arrival);
            assert_eq!(a.net, 100_000);
            assert_eq!(a.series, run(job).unwrap().series);
            let b = run(Job {
                policy: Policy::Fixed,
                half_width: 0,
                ..job
            })
            .unwrap();
            assert!(b
                .series
                .iter()
                .all(|&(t, _, n)| t < job.ticks || n == b.net));
            assert!(b.first_price.is_none_or(|p| p == b.arrival));
        }
    }

    #[test]
    fn price_collar_preserves_limits_and_does_not_force_trades() {
        let mut w = World::new(0, CASH, &mut ChaCha8Rng::seed_from_u64(17));
        w.bounds = Some((1000, 1000));
        let ask = |price| Intent {
            side: Sell,
            price,
            qty: 100,
            rest: true,
        };
        w.send(1, ask(1001));
        assert!(w.book.best(Sell).is_none());
        w.send(2, ask(990));
        assert_eq!(w.book.best(Sell), Some(1000));
        w.send(
            0,
            Intent {
                side: Buy,
                price: 1005,
                qty: 100,
                rest: false,
            },
        );
        assert_eq!(w.book.last, 1000);
        assert_eq!(w.owners[0].shares[0], 100);
        w.audit();
        let r = run(Job {
            collar: Some(0),
            ..sample()
        })
        .unwrap();
        assert_eq!((r.low, r.high, r.close), (r.arrival, r.arrival, r.arrival));
        assert_eq!(r.rv_pct, 0.0);
        assert!(r.net > 0);
    }

    #[test]
    fn delayed_queue_replenishes_only_after_full_clip() {
        let j = Job {
            policy: Policy::Fixed,
            collar: Some(0),
            half_width: 0,
            trace: true,
            delay: 50,
            clip: Some(1000),
            ticks: 2000,
            shock: 50,
            ..sample()
        };
        let r = run(j).unwrap();
        assert!(r.series.iter().all(|&(t, _, q)| t > 50 || q == 0));
        assert!(r.net > 1000);
        assert!(r
            .series
            .windows(2)
            .all(|w| w[1].2 - w[0].2 <= 1000 * i64::from(w[1].0 - w[0].0)));
    }

    #[test]
    fn symmetric_band_rejects_better_but_out_of_band_quotes() {
        let mut book = StockMarket::new(1000, 10);
        book.add(Resting {
            id: 1,
            account: 1,
            side: Sell,
            price: 990,
            qty: 100,
            reserve_per_share: 0,
        });
        let job = Job {
            half_width: 5,
            ..sample()
        };
        assert!(job.order(0, 100, 0, 1000, &book).is_none());
        assert!(run(Job { percent: 0, ..job }).is_err());
    }
}
