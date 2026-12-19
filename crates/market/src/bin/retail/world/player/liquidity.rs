//! Offline measurements for tools.trading_world.liquidity. Compiled only by
//! cargo test. The player, clock, agents and book are the desk's own.
use super::*;
use plans::background::MAKER_SEATS;
use std::io::{BufWriter, Write};

mod mechanisms;

#[derive(Deserialize)]
struct Study {
    root: String,
    out: String,
    code: String,
    cases: Vec<Run>,
    arms: Vec<Arm>,
    follow: Vec<usize>,
    #[serde(default)]
    mechanisms: bool,
    #[serde(default)]
    components: bool,
    #[serde(default)]
    elastic_refill: bool,
}

#[derive(Deserialize)]
struct Run {
    job: Job,
    at: Vec<usize>,
}

#[derive(Deserialize)]
struct Arm {
    name: String,
    qty: i64,
    slip: i64,
    #[serde(default)]
    rest: bool,
    // Spread a target over this many half-second slots, retrying shortfalls.
    #[serde(default)]
    duration: usize,
    #[serde(default)]
    exit: bool,
    #[serde(default)]
    wait: usize,
    #[serde(default)]
    fixed: bool,
    #[serde(default)]
    urgent: bool,
}

fn group(w: &World, retail: usize, id: u32) -> usize {
    let i = id as usize;
    if i <= retail {
        0
    } else if i <= w.population {
        1
    } else {
        2
    }
}

fn opposite(w: &World, sign: i64) -> Option<i64> {
    w.book.best(if sign > 0 { Sell } else { Buy })
}

#[derive(Default, Clone, Copy, Serialize, PartialEq, Eq, Debug)]
struct Top {
    last: i64,
    bid: i64,
    bq: i64,
    ask: i64,
    aq: i64,
}

impl Top {
    fn read(w: &World) -> Self {
        let (bid, bq, _) = w.book.price_levels(Buy).next_back().unwrap_or_default();
        let (ask, aq, _) = w.book.price_levels(Sell).next().unwrap_or_default();
        Self {
            last: w.book.last,
            bid,
            bq,
            ask,
            aq,
        }
    }
}

#[derive(Default, Serialize)]
struct Supply {
    // All opposite liquidity through the ORIGINAL best, and through the
    // original best + 5 ticks. Further levels don't count as restored.
    at_or_better: i64,
    band: i64,
    all: i64,
    by: [i64; 3],
    fresh: [i64; 3],
}

fn supply(w: &World, retail: usize, sign: i64, best: i64, seq: u64) -> Supply {
    let mut s = Supply::default();
    for o in w.book.resting_orders() {
        if (o.side == Sell) != (sign > 0) {
            continue;
        }
        s.all += o.qty;
        let distance = (o.price - best) * sign;
        if distance <= 0 {
            s.at_or_better += o.qty;
        }
        if distance <= 5 {
            let i = group(w, retail, o.account);
            s.band += o.qty;
            s.by[i] += o.qty;
            if o.id > seq {
                s.fresh[i] += o.qty;
            }
        }
    }
    s
}

#[derive(Default, Clone, Copy, Serialize, Debug, PartialEq, Eq)]
struct Flow {
    volume: i64,
    // Signed taker flow against other bots only, by group. A passive
    // player fill is a separate observation, not counted as follow-on.
    net: [i64; 3],
    active: [i64; 3],
    passive: [i64; 3],
    lots: [i64; 3],
}

impl Flow {
    fn read(&mut self, w: &World, retail: usize) {
        for e in &w.book.tape {
            self.volume += e.qty;
            let g = group(w, retail, e.taker);
            if e.taker == 0 {
                self.active[group(w, retail, e.maker)] += e.qty;
            } else if e.maker == 0 {
                self.passive[g] += e.qty;
            } else {
                self.net[g] += if e.aggressor == Buy { e.qty } else { -e.qty };
                self.lots[g] += e.qty;
            }
        }
    }
}

struct Natural {
    retail: usize,
    rows: Vec<Idle>,
}

#[derive(Default, Clone, Copy, PartialEq, Eq, Debug)]
struct Idle {
    top: Top,
    flow: Flow,
    levels: [usize; 2],
    band: [i64; 2],
    all: [i64; 2],
}

impl Participant for Natural {
    fn observe(&mut self, w: &World, _: usize) {
        let mut r = Idle {
            top: Top::read(w),
            ..Idle::default()
        };
        r.flow.read(w, self.retail);
        for (i, side, best) in [(0, Buy, r.top.bid), (1, Sell, r.top.ask)] {
            for (price, qty, _) in w.book.price_levels(side) {
                r.all[i] += qty;
                r.levels[i] += 1;
                if (price - best).abs() <= 5 {
                    r.band[i] += qty;
                }
            }
        }
        self.rows.push(r);
    }
}

fn save_idle(path: &Path, rows: &[Idle]) -> Result<()> {
    let mut out = BufWriter::new(fs::File::create(path)?);
    writeln!(out,"last,bid,bq,ask,aq,volume,retail_net,maker_net,background_net,retail_qty,maker_qty,background_qty,bid_levels,ask_levels,bid_band,ask_band,bid_all,ask_all")?;
    for r in rows {
        let t = r.top;
        let f = r.flow;
        writeln!(
            out,
            "{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{},{}",
            t.last,
            t.bid,
            t.bq,
            t.ask,
            t.aq,
            f.volume,
            f.net[0],
            f.net[1],
            f.net[2],
            f.lots[0],
            f.lots[1],
            f.lots[2],
            r.levels[0],
            r.levels[1],
            r.band[0],
            r.band[1],
            r.all[0],
            r.all[1]
        )?;
    }
    out.flush()?;
    Ok(())
}

#[derive(Serialize)]
struct Point {
    elapsed: usize,
    top: Top,
    position: i64,
    flow: Flow,
    supply: Option<Supply>,
    net: f64,
}

#[derive(Serialize)]
struct First {
    before: Top,
    supply: Supply,
    after: Top,
    left: Supply,
    filled: i64,
    value: i64,
    // [taker group, maker group, signed quantity, price]. -1 = player.
    next: Option<[i64; 4]>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    tape: Vec<[i64; 4]>,
}

struct Meter<'a> {
    player: Player,
    sign: i64,
    best: i64,
    first: Option<First>,
    seq: u64,
    end_of_order: usize,
    swept: [bool; MAKER_SEATS],
    start: usize,
    flow: Flow,
    follow: &'a [usize],
    path: Vec<Point>,
}

impl Participant for Meter<'_> {
    fn submit(&mut self, w: &mut World, minute: usize, half: usize) {
        if self.first.is_none() {
            self.seq = w.seq;
            let retail = self.player.retail;
            let read = |w: &World| supply(w, retail, self.sign, self.best, self.seq);
            let before = Top::read(w);
            let available = read(w);
            self.player.submit(w, minute, half);
            self.end_of_order = w.book.tape.len();
            self.first = Some(First {
                before,
                supply: available,
                after: Top::read(w),
                left: read(w),
                filled: w.a[0].pos.abs(),
                value: w.a[0].ledger.abs(),
                next: None,
                tape: vec![],
            });
        } else {
            self.player.submit(w, minute, half);
        }
    }

    fn observe(&mut self, w: &World, step: usize) {
        self.player.observe(w, step);
        self.flow.read(w, self.player.retail);
        self.swept = [false; MAKER_SEATS];
        for e in &w.book.tape {
            if e.taker == 0 && e.maker as usize > w.population + 4 {
                self.swept[e.maker as usize - w.population - 5] = true;
            }
        }
        if step == self.start {
            let role = |id| {
                if id == 0 {
                    -1
                } else {
                    group(w, self.player.retail, id) as i64
                }
            };
            let first = self.first.as_mut().unwrap();
            for (j, e) in w.book.tape.iter().enumerate() {
                let item = [
                    role(e.taker),
                    role(e.maker),
                    if e.aggressor == Buy { e.qty } else { -e.qty },
                    e.price,
                ];
                if j == self.end_of_order {
                    first.next = Some(item);
                }
                if self.start == 0 {
                    first.tape.push(item);
                }
            }
        }
        let elapsed = step + 1 - self.start;
        if self.follow.get(self.path.len()) == Some(&elapsed) {
            self.path.push(Point {
                elapsed,
                top: Top::read(w),
                position: self.player.position.abs(),
                flow: self.flow,
                net: self.player.net(w),
                supply: (elapsed <= 20)
                    .then(|| supply(w, self.player.retail, self.sign, self.best, self.seq)),
            });
        }
    }
}

fn player(retail: usize, w: &World) -> Player {
    let px = w.book.last;
    // Starts between closes are allowed. The observer needs an open candle.
    Player {
        retail,
        chart: Chart {
            candles: vec![[px, px, px, px, 0]],
        },
        ..Default::default()
    }
}

fn submit(
    b: &Branch<'_>,
    p: &mut Player,
    step: usize,
    qty: i64,
    slip: i64,
    rest: bool,
) -> Result<()> {
    let w = &b.market.s.w;
    if qty != 0 {
        if let Some(px) = opposite(w, qty.signum()) {
            p.place(w, b.market.job, step, qty, px + slip * qty.signum(), rest)?;
        }
    }
    Ok(())
}

fn verify(b: &Branch<'_>, p: &Player) {
    if b.market.job.audit {
        let w = &b.market.s.w;
        w.audit();
        assert_eq!(p.position, w.a[0].pos);
        assert_eq!(
            p.fills.iter().map(|e| e.signed * e.price).sum::<i64>(),
            w.a[0].ledger
        );
        assert_eq!(
            p.traded,
            p.fills.iter().map(|e| e.signed.abs()).sum::<i64>()
        );
    }
}

// Fork after one minute, close at the current opposite +/-5 repeatedly.
// Leave the original intervention alone to measure longer-lived impact.
fn unwind(b: &Branch<'_>, p: &Player, step: usize) -> Result<Value> {
    let mut live = b.fork();
    let mut seller = Player {
        position: p.position,
        average: p.average,
        traded: p.traded,
        ..player(p.retail, &b.market.s.w)
    };
    let mut left = Vec::new();
    let mut duration = 0;
    for j in 0..120 {
        if seller.position != 0 {
            let qty = -seller.position;
            submit(&live, &mut seller, step + j, qty, 5, false)?;
            live.drive(step + j, step + j + 1, &mut seller)?;
            duration += 1;
        }
        if [0, 1, 3, 9, 19, 59, 119].contains(&j) {
            left.push(seller.position.abs());
        }
    }
    if live.market.job.audit {
        live.market.s.w.audit();
        let w = &live.market.s.w;
        assert_eq!(seller.position, w.a[0].pos);
        assert_eq!(
            p.fills
                .iter()
                .chain(&seller.fills)
                .map(|e| e.signed * e.price)
                .sum::<i64>(),
            w.a[0].ledger
        );
    }
    Ok(json!({"left":left, "steps":duration, "net":seller.net(&live.market.s.w)}))
}

fn trial(
    base: &Branch<'_>,
    start: usize,
    sign: i64,
    a: &Arm,
    follow: &[usize],
    out: &mut impl Write,
) -> Result<()> {
    let w = &base.market.s.w;
    let Some(best) = opposite(w, sign) else {
        return Ok(());
    };
    let mut b = base.fork();
    let retail = b.market.job.retail;
    let mut m = Meter {
        player: player(retail, w),
        sign,
        best,
        first: None,
        seq: 0,
        end_of_order: 0,
        swept: [false; MAKER_SEATS],
        start,
        flow: Flow::default(),
        follow,
        path: Vec::with_capacity(follow.len()),
    };
    let duration = a.duration.max(1);
    ensure!(duration <= 120 && !(duration > 1 && a.rest));
    let mut time = start;
    let mut delayed = 0;
    for k in 1..=duration {
        let goal = if a.urgent {
            a.qty
        } else {
            (a.qty * k as i64 + duration as i64 - 1) / duration as i64
        };
        let qty = sign * goal - m.player.position;
        if a.fixed && qty != 0 {
            m.player.place(
                &b.market.s.w,
                b.market.job,
                time,
                qty,
                best + sign * a.slip,
                a.rest,
            )?;
        } else {
            submit(&b, &mut m.player, time, qty, a.slip, a.rest)?;
        }
        b.drive(time, time + 1, &mut m)?;
        if a.wait > 0 {
            delayed += b
                .market
                .bg
                .delay_depleted(&b.market.s.w, time, &m.swept, a.wait);
        }
        time += 1;
    }
    b.drive(time, start + 120, &mut m)?;
    if m.player.open().is_some() {
        m.player
            .cancel(&mut b.market.s.w, start + 120, Status::Canceled)?;
    }
    verify(&b, &m.player);
    let exit = if a.exit {
        Some(unwind(&b, &m.player, start + 120)?)
    } else {
        None
    };
    b.drive(start + 120, start + follow.last().unwrap(), &mut m)?;
    verify(&b, &m.player);
    let first = m.first.unwrap();
    if b.market.job.audit {
        ensure!(m.path.len() == follow.len());
        let allowed = if a.slip == 5 {
            first.supply.band
        } else {
            first.supply.all
        };
        ensure!(first.filled <= allowed && first.filled == first.supply.all - first.left.all);
        ensure!(m.flow.active.iter().chain(&m.flow.passive).sum::<i64>() == m.player.traded);
    }
    let row = json!({
        "start":start,"side":sign,"arm":a.name,"screen":Top::read(w),
        "visible":supply(w, retail, sign, best, w.seq),
        "first":first,"path":m.path,"exit":exit,"orders":m.player.orders.len(),
        "avg":m.player.average, "delayed":delayed
    });
    serde_json::to_writer(&mut *out, &row)?;
    writeln!(out)?;
    Ok(())
}

#[test]
#[ignore = "uses the local case archive, run with python -B -m tools.trading_world.liquidity"]
fn liquidity_study() -> Result<()> {
    let cfg: Study = serde_json::from_slice(&fs::read(std::env::var("LIQUIDITY_JOB")?)?)?;
    let root = Path::new(&cfg.root);
    let dir = Path::new(&cfg.out);
    let (model, activity) = load_models(&root.join("models"), &cfg.code)?;
    let cases = Cases::load(&root.join("runs/retail-cohorts/book"), &cfg.code)?;
    let horizon = *cfg.follow.last().unwrap();
    ensure!(cfg.follow.is_sorted() && horizon >= 120);
    for Run { job, at } in cfg.cases {
        let mut bg = Agents::historical(&cases, job)?;
        if cfg.elastic_refill {
            ensure!(job.execution == Some(Rule::Curve) && !cfg.mechanisms);
            bg.allow_elastic_refill();
        }
        let base = Market::build(&model, &activity, job, bg)?;
        let mut live = Branch::new(&base);
        let mut natural = Natural {
            retail: job.retail,
            rows: Vec::with_capacity(END),
        };
        let name = format!("{}-{}", cfg.code, job.seed);
        if cfg.mechanisms {
            mechanisms::run(
                &base,
                &at,
                &cfg.arms,
                &dir.join(format!("{name}.jsonl")),
                cfg.components,
            )?;
            continue;
        }
        let mut out = BufWriter::new(fs::File::create(dir.join(format!("{name}.jsonl")))?);
        let mut controls = Vec::new();
        let mut t = 0;
        for start in at {
            ensure!(t <= start && start + horizon <= END);
            live.drive(t, start, &mut natural)?;
            if job.audit {
                // A fork, even part way through a bar, must be an exact
                // no-trade control. Compare all quotes and signed flow.
                let mut other = live.fork();
                let mut test = Natural {
                    retail: job.retail,
                    rows: Vec::new(),
                };
                other.drive(start, start + horizon, &mut test)?;
                let mut twin = live.fork();
                let mut p = player(job.retail, &live.market.s.w);
                for (k, r) in test.rows.iter().enumerate() {
                    twin.drive(start + k, start + k + 1, &mut p)?;
                    assert_eq!(Top::read(&twin.market.s.w), r.top);
                }
                verify(&twin, &p);
                controls.push((start, test.rows));
            }
            for arm in &cfg.arms {
                for sign in [1, -1] {
                    trial(&live, start, sign, arm, &cfg.follow, &mut out)?;
                }
            }
            t = start;
        }
        live.drive(t, END, &mut natural)?;
        ensure!(natural.rows.len() == END);
        for (start, rows) in controls {
            assert_eq!(natural.rows[start..start + horizon], rows);
        }
        out.flush()?;
        save_idle(&dir.join(format!("{name}.csv")), &natural.rows)?;
        eprintln!("{name} complete");
    }
    Ok(())
}
