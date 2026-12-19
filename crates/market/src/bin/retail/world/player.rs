//! Demand-driven, local player session. No wall clock and no lookahead.
//! Account zero is the external seat already used by the pressure tests.
use super::*;
use plans::background::{Agents, Cases, Rule, VolumeClock};

#[cfg(test)]
mod divergence;
pub(crate) mod experiment;
#[cfg(test)]
mod liquidity;
mod operator;
use operator::{Auto, Operator, Roles};

#[derive(Deserialize)]
#[serde(untagged)]
enum Opening {
    Plain(Job),
    WithRoles(SeatSetup),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SeatSetup {
    job: Job,
    roles: Roles,
}

const END: usize = 480 * 120;
const BAR: usize = 20; // half-second slots per ten-second candle
const MAX_ADVANCE: usize = 10 * 120;

#[derive(Deserialize, Debug)]
#[serde(rename_all = "snake_case", tag = "op", deny_unknown_fields)]
enum Command {
    State,
    Reset,
    Finish,
    Restart {
        seed: u64,
        mode: VolumeClock,
        execution: Option<Rule>,
        #[serde(default)]
        roles: Roles,
    },
    Advance {
        steps: usize,
    },
    Order {
        signed: i64,
        limit: i64,
        rest: bool,
    },
    Close {
        limit: i64,
    },
    Cancel,
}

#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Status {
    Queued,
    Open,
    Filled,
    Ioc,
    Canceled,
    Expired,
}

// Wire fields stay in the same order as the original JSON maps.
#[derive(Clone, Serialize)]
struct Ticket {
    #[serde(skip_serializing_if = "Option::is_none")]
    tag: Option<&'static str>,
    at: usize,
    filled: i64,
    limit: i64,
    rest: bool,
    signed: i64,
    status: Status,
    updated: usize,
    value: i64,
}

#[derive(Clone, Serialize)]
struct Fill {
    at: usize,
    id: usize,
    // Group of the actual counterparty, not an inferred motive.
    other: &'static str,
    passive: bool,
    price: i64,
    signed: i64,
}

/// Use actual unscaled contracts. World.history has already been normalized
/// to a reference population and is unsuitable for display or trade review.
#[derive(Clone, Default)]
struct Chart {
    candles: Vec<[i64; 5]>,
}

impl Participant for Chart {
    fn observe(&mut self, w: &World, step: usize) {
        if step.is_multiple_of(BAR) {
            let open = self.candles.last().map_or(w.bar.o, |bar| bar[3]);
            self.candles.push([open, open, open, open, 0]);
        }
        let bar = self.candles.last_mut().unwrap();
        for trade in &w.book.tape {
            bar[1] = bar[1].max(trade.price);
            bar[2] = bar[2].min(trade.price);
            bar[3] = trade.price;
            bar[4] += trade.qty;
        }
    }
}

#[derive(Default, Clone)]
struct Player {
    chart: Chart,
    orders: Vec<Ticket>,
    fills: Vec<Fill>,
    retail: usize,
    // Keep average cost in double precision for partial closes. Authoritative
    // inventory and cash always come from World, including for passive fills.
    position: i64,
    average: f64,
    traded: i64,
    peak: f64,
    drawdown: f64,
}

impl Player {
    fn open(&self) -> Option<&Ticket> {
        self.orders.last().filter(|o| o.status == Status::Open)
    }

    fn net(&self, w: &World) -> f64 {
        let a = &w.a[0];
        (a.pos * w.book.last - a.ledger) as f64 - self.traded as f64 * 0.5
    }

    fn margin(w: &World) -> i64 {
        w.a[0].pos.abs() * (w.book.last / 10).max(1)
    }

    // Reserve the larger loss from marking at last or at the worst allowed
    // execution price. A pure reduction is always allowed through.
    fn required(w: &World, signed: i64, limit: i64) -> f64 {
        let position = w.a[0].pos;
        let delta = limit - w.book.last;
        let loss = (delta * signed).max(-delta * position).max(0);
        let per_lot = (limit.max(w.book.last) / 10).max(1);
        ((position + signed).abs() * per_lot + loss) as f64 + signed.abs() as f64 * 0.5
    }

    fn place(
        &mut self,
        w: &World,
        job: Job,
        step: usize,
        signed: i64,
        limit: i64,
        rest: bool,
    ) -> Result<()> {
        ensure!(self.open().is_none(), "请先撤销当前挂单");
        let cap = job.dose * 5;
        ensure!(
            signed != 0 && (-cap * 2..=cap * 2).contains(&signed),
            "委托数量超出范围"
        );
        ensure!(
            limit > 0 && (limit - w.book.last).abs() <= (w.book.last / 10).max(100),
            "限价须在最新价的 ±10% 内（最少允许 100 跳）"
        );
        let pos = w.a[0].pos;
        let reducing = pos * signed < 0 && signed.abs() <= pos.abs();
        ensure!((pos + signed).abs() <= cap, "超出本局持仓上限");
        if !reducing {
            let equity = job.capital as f64 + self.net(w);
            ensure!(
                equity >= Self::margin(w) as f64 && equity >= Self::required(w, signed, limit),
                "可用保证金不足，请减少手数或先减仓"
            );
        }
        self.orders.push(Ticket {
            tag: None,
            at: step + 1,
            signed,
            limit,
            rest,
            filled: 0,
            value: 0,
            status: Status::Queued,
            updated: step + 1,
        });
        Ok(())
    }

    fn cancel(&mut self, w: &mut World, step: usize, status: Status) -> Result<()> {
        let o = self
            .orders
            .last_mut()
            .filter(|o| o.status == Status::Open)
            .ok_or_else(|| anyhow::anyhow!("当前没有待撤委托"))?;
        let left = w.book.cancel(std::mem::take(&mut w.a[0].order));
        ensure!(left == o.signed.abs() - o.filled, "挂单余量与订单簿不一致");
        o.status = status;
        o.updated = step;
        Ok(())
    }

    fn fill(&mut self, signed: i64, price: i64) {
        let pos = self.position;
        let new = pos + signed;
        if new == 0 {
            self.average = 0.;
        } else if new.signum() != pos.signum() {
            self.average = price as f64;
        } else if pos.signum() == signed.signum() {
            self.average += (price as f64 - self.average) * signed as f64 / new as f64;
        }
        self.position = new;
        self.traded += signed.abs();
    }

    fn account(&self, w: &World, j: Job) -> Value {
        let a = &w.a[0];
        let net = self.net(w);
        let floating = (w.book.last as f64 - self.average) * a.pos as f64;
        let equity = j.capital as f64 + net;
        let margin = Self::margin(w);
        let reserved = self.open().map_or(0., |o| {
            let left = o.signed.signum() * (o.signed.abs() - o.filled);
            (Self::required(w, left, o.limit) - margin as f64).max(0.)
        });
        json!({
            "capital":j.capital, "cap":j.dose * 5, "position":a.pos, "average":self.average,
            "net":net, "floating":floating, "realized":net - floating, "equity":equity,
            "fees":self.traded as f64 * 0.5, "traded":self.traded, "margin":margin,
            "reserved":reserved, "free":equity-margin as f64-reserved, "drawdown":self.drawdown
        })
    }
}

impl Participant for Player {
    fn submit(&mut self, w: &mut World, _: usize, _: usize) {
        if let Some(o) = self
            .orders
            .last_mut()
            .filter(|o| o.status == Status::Queued)
        {
            w.submit(0, o.signed, o.limit, o.rest, Reason::Normal);
            o.status = Status::Open;
        }
    }

    fn observe(&mut self, w: &World, step: usize) {
        self.chart.observe(w, step);
        if self.open().is_some() {
            let id = self.orders.len();
            for e in &w.book.tape {
                if e.maker != 0 && e.taker != 0 {
                    continue;
                }
                let passive = e.maker == 0;
                let other = if passive { e.taker } else { e.maker } as usize;
                let other = if other <= self.retail {
                    "retail"
                } else if other <= w.population {
                    "maker"
                } else {
                    "background"
                };
                let signed = if (e.aggressor == Buy) != passive {
                    e.qty
                } else {
                    -e.qty
                };
                self.fill(signed, e.price);
                let o = self.orders.last_mut().unwrap();
                o.filled += e.qty;
                o.value += e.price * e.qty;
                o.updated = step + 1;
                self.fills.push(Fill {
                    id,
                    at: step + 1,
                    signed,
                    price: e.price,
                    passive,
                    other,
                });
            }
            let o = self.orders.last_mut().unwrap();
            if o.signed.abs() == o.filled {
                o.status = Status::Filled;
            } else if !o.rest {
                o.status = Status::Ioc;
            }
        }
        let net = self.net(w);
        self.peak = self.peak.max(net);
        self.drawdown = self.drawdown.max(self.peak - net);
    }
}

type Historical<'a> = Market<'a, Agents<'a>>;

struct Branch<'a> {
    market: Historical<'a>,
    minute: Option<Minute>,
}

impl<'a> Branch<'a> {
    fn new(base: &Historical<'a>) -> Self {
        Self {
            market: base.fork(),
            minute: None,
        }
    }

    // Commands arrive between half-second slots, after all observers have
    // consumed the tape. A fork inside a minute also needs its current OHLCV,
    // decision and maker cursors, and unfinished accounting.
    fn fork(&self) -> Self {
        debug_assert!(self.market.s.w.book.tape.is_empty());
        let mut market = self.market.fork();
        market.s.w.bar.clone_from(&self.market.s.w.bar);
        Self {
            market,
            minute: self.minute.clone(),
        }
    }

    fn drive(&mut self, start: usize, end: usize, actor: &mut impl Participant) -> Result<()> {
        self.drive_priced(start, end, actor, &mut ())
    }

    fn drive_priced(
        &mut self,
        mut start: usize,
        end: usize,
        actor: &mut impl Participant,
        quotes: &mut impl clock::QuoteClock,
    ) -> Result<()> {
        while start < end {
            let minute = start / 120;
            let offset = minute * 120;
            let state = self
                .minute
                .get_or_insert_with(|| self.market.begin_minute(minute, offset));
            debug_assert_eq!(offset + state.half, start);
            let stop = (end - offset).min(120);
            self.market
                .advance(state, stop, actor, &mut Stream::Live, quotes)?;
            if stop == 120 {
                self.market.close_minute(self.minute.take().unwrap())?;
            }
            start = offset + stop;
        }
        Ok(())
    }
}

#[derive(Default)]
struct Cursor {
    bar: usize,
    order: usize,
    fill: usize,
}

struct Control<'a> {
    branch: Branch<'a>,
    chart: Chart,
}

struct Game<'a> {
    live: Branch<'a>,
    control: Option<Box<Control<'a>>>,
    player: Player,
    operator: Option<Operator>,
    step: usize,
}

// Serialize directly from the existing slices. In particular, opening and
// synchronizing need not allocate a JSON tree for 28,080 prehistory candles.
#[derive(Serialize)]
struct Snapshot<'a> {
    account: Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    bot: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    crowd: Option<Value>,
    asks: Vec<(i64, i64, usize)>,
    bar_from: usize,
    baseline: i64,
    bids: Vec<(i64, i64, usize)>,
    end: usize,
    fill_from: usize,
    fills: &'a [Fill],
    idle: &'a [[i64; 5]],
    last: i64,
    live: &'a [[i64; 5]],
    order_from: usize,
    orders: &'a [Ticket],
    step: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    warm: Option<&'a [[i64; 5]]>,
}

impl<'a> Game<'a> {
    fn new(base: &Historical<'a>, roles: Roles) -> Self {
        debug_assert_eq!(base.crowd.is_some(), roles.crowd);
        let live = Branch::new(base);
        let w = &base.s.w;
        let unit = base.s.unit();
        let operator = Operator::new(roles.operator, base.job, unit, w.book.last);
        Self {
            live,
            operator,
            control: None,
            player: Player {
                retail: base.job.retail,
                ..Player::default()
            },
            step: 0,
        }
    }

    fn cursor(&self) -> Cursor {
        // Replace the current unclosed bar and the one order that may be
        // resting. The rest of the browser's history is immutable.
        Cursor {
            bar: self.step / BAR,
            order: self.player.orders.len().saturating_sub(1),
            fill: self.player.fills.len(),
        }
    }

    fn accept(&mut self, cmd: Command) -> Result<usize> {
        let w = &mut self.live.market.s.w;
        let j = self.live.market.job;
        ensure!(self.step < END, "本局已结束，请选择重来或新局");
        ensure!(
            self.operator.is_none() || matches!(cmd, Command::Advance { .. } | Command::Finish),
            "操盘 bot 正在使用本局账户。请新开手动局再下单"
        );
        match cmd {
            Command::Finish => {
                ensure!(
                    self.operator.is_some() || (w.a[0].pos == 0 && self.player.open().is_none()),
                    "手动盘请先平仓并撤销挂单，再快进收局"
                );
                Ok(END - self.step)
            }
            Command::Advance { steps } => {
                ensure!((1..=MAX_ADVANCE).contains(&steps), "每次最多推进 10 分钟");
                Ok(steps.min(END - self.step))
            }
            Command::Order {
                signed,
                limit,
                rest,
            } => {
                self.player.place(w, j, self.step, signed, limit, rest)?;
                Ok(1)
            }
            Command::Close { limit } => {
                ensure!(w.a[0].pos != 0, "当前没有持仓");
                self.player
                    .place(w, j, self.step, -w.a[0].pos, limit, false)?;
                Ok(1)
            }
            Command::Cancel => {
                self.player.cancel(w, self.step, Status::Canceled)?;
                Ok(0)
            }
            Command::State | Command::Reset | Command::Restart { .. } => unreachable!(),
        }
    }

    fn drive_live(&mut self, end: usize, horizon: usize) -> Result<()> {
        self.drive_live_with(end, horizon, &mut ())
    }

    fn drive_live_with(
        &mut self,
        end: usize,
        horizon: usize,
        quotes: &mut impl clock::QuoteClock,
    ) -> Result<()> {
        if let Some(bot) = &mut self.operator {
            let job = self.live.market.job;
            self.live.drive_priced(
                self.step,
                end,
                &mut Auto {
                    player: &mut self.player,
                    bot,
                    job,
                    end: horizon,
                },
                quotes,
            )?;
        } else {
            self.live
                .drive_priced(self.step, end, &mut self.player, quotes)?;
        }
        if end == horizon && self.player.open().is_some() {
            self.player
                .cancel(&mut self.live.market.s.w, end, Status::Expired)?;
        }
        self.step = end;
        Ok(())
    }

    fn advance(&mut self, steps: usize) -> Result<()> {
        let end = self.step + steps;
        // A queued ticket is still private to Player until the next slot.
        // Split before the first such slot, even if the order never fills.
        // From then on the control has independent queues, accounts and RNGs.
        if self.control.is_none() && (self.operator.is_some() || !self.player.orders.is_empty()) {
            self.control = Some(Box::new(Control {
                branch: self.live.fork(),
                chart: self.player.chart.clone(),
            }));
        }
        let start = self.step;
        self.drive_live(end, END)?;
        if let Some(control) = &mut self.control {
            control.branch.drive(start, end, &mut control.chart)?;
        }
        if self.live.market.job.audit {
            self.audit_account()?;
            if let Some(control) = &self.control {
                control.branch.market.s.w.audit();
                ensure!(
                    control.chart.candles.len() == end.div_ceil(BAR),
                    "control cursor mismatch"
                );
            } else {
                ensure!(self.player.orders.is_empty(), "missing player fork");
            }
        }
        Ok(())
    }

    fn audit_account(&self) -> Result<()> {
        let w = &self.live.market.s.w;
        w.audit();
        if let Some(crowd) = &self.live.market.crowd {
            crowd.audit(w)?;
        }
        let end = self.step;
        let ledger: i64 = self.player.fills.iter().map(|e| e.signed * e.price).sum();
        ensure!(
            self.player.position == w.a[0].pos
                && ledger == w.a[0].ledger
                && self.player.traded
                    == self
                        .player
                        .fills
                        .iter()
                        .map(|e| e.signed.abs())
                        .sum::<i64>(),
            "player fills disagree with clearing"
        );
        let outstanding: i64 = w
            .book
            .resting_orders()
            .filter(|o| o.account == 0)
            .map(|o| o.qty)
            .sum();
        ensure!(
            self.player.open().map_or(0, |o| o.signed.abs() - o.filled) == outstanding,
            "player queue mismatch"
        );
        ensure!(
            self.player.chart.candles.len() == end.div_ceil(BAR),
            "chart cursor mismatch"
        );
        Ok(())
    }

    fn snapshot(&self, from: Cursor, warm: Option<&Chart>) -> Result<String> {
        let w = &self.live.market.s.w;
        let p = &self.player;
        let (baseline, chart) = match &self.control {
            Some(c) => (c.branch.market.s.w.book.last, &c.chart),
            None => (w.book.last, &p.chart),
        };
        // Never reveal private crowd motives during play.
        let crowd = self
            .live
            .market
            .crowd
            .as_ref()
            .filter(|_| self.step == END)
            .map(|c| {
                let live = c.report(w);
                let idle = self.control.as_ref().and_then(|b| {
                    let market = &b.branch.market;
                    market.crowd.as_ref().map(|c| c.report(&market.s.w))
                });
                json!({"live":live,"idle":idle.as_ref().unwrap_or(&live)})
            });
        Ok(serde_json::to_string(&Snapshot {
            account: p.account(w, self.live.market.job),
            bot: self.operator.as_ref().map(Operator::status),
            crowd,
            asks: w.book.price_levels(Sell).take(10).collect(),
            bar_from: from.bar,
            baseline,
            bids: w.book.price_levels(Buy).rev().take(10).collect(),
            end: END,
            fill_from: from.fill,
            fills: &p.fills[from.fill..],
            idle: &chart.candles[from.bar..],
            last: w.book.last,
            live: &p.chart.candles[from.bar..],
            order_from: from.order,
            orders: &p.orders[from.order..],
            step: self.step,
            warm: warm.map(|h| h.candles.as_slice()),
        })?)
    }
}

/// One validated job on the first line, then one reply per command. Treat
/// invalid user input as recoverable, but never continue a failed simulation.
pub(crate) fn run(root: &Path, code: &str, dir: &Path) -> Result<()> {
    let mut lines = io::stdin().lock().lines();
    let opening: Opening = serde_json::from_str(
        &lines
            .next()
            .ok_or_else(|| anyhow::anyhow!("missing player job"))??,
    )?;
    let (j, mut roles) = match opening {
        Opening::Plain(job) => (job, Roles::default()),
        Opening::WithRoles(s) => (s.job, s.roles),
    };
    ensure!(
        j.warm >= 4680 && j.warm.is_multiple_of(30) && j.retail >= N && !j.paired,
        "invalid player job"
    );
    let (m, activity) = load_models(root, code)?;
    let cases = Cases::load(dir, code)?;
    let prepare = |job, crowd| -> Result<_> {
        let bg = Agents::historical(&cases, job)?;
        let mut warm = Chart::default();
        let base = Market::warm_accounts(&m, &activity, job, bg, &mut warm, crowd)?;
        Ok((base, warm))
    };
    // Keep only pristine openings. Active games always trade on a fork,
    // so returning to a recent seed cannot resurrect a position or order.
    const PREVIOUS_OPENINGS: usize = 3;
    let mut previous: VecDeque<(Historical<'_>, Chart)> = VecDeque::new();
    let (mut base, mut warm) = prepare(j, roles.crowd)?;
    let mut game = Game::new(&base, roles);
    println!("{}", game.snapshot(Cursor::default(), Some(&warm))?);
    for line in lines {
        let line = line?;
        let reply = match serde_json::from_str::<Command>(&line) {
            Ok(Command::State) => game.snapshot(Cursor::default(), Some(&warm))?,
            Ok(Command::Reset) => {
                game = Game::new(&base, roles);
                game.snapshot(Cursor::default(), Some(&warm))?
            }
            Ok(Command::Restart {
                seed,
                mode,
                execution,
                roles: next_roles,
            }) => {
                // Old clients omit execution and keep the worker's current rule.
                // Desk presets share the complete Recover warm-up; no live
                // state may change the rule partway through an order.
                if !(1..=i32::MAX as u64).contains(&seed)
                    || !matches!(
                        mode,
                        VolumeClock::Parent | VolumeClock::Rolling | VolumeClock::Quantile
                    )
                    || base.job.volume_clock.is_none()
                    || execution.is_some_and(|rule| {
                        !matches!(rule, Rule::Tasks | Rule::Curve)
                            || !matches!(base.job.execution, Some(Rule::Tasks | Rule::Curve))
                    })
                {
                    json!({"error":"无效的新局参数"}).to_string()
                } else {
                    let job = Job {
                        seed,
                        volume_clock: Some(mode),
                        execution: execution.or(base.job.execution),
                        ..base.job
                    };
                    // Crowd members must trade throughout warm-up. A
                    // matching seed alone cannot identify an opening.
                    let same = |m: &Historical<'_>| {
                        m.job.seed == seed && m.crowd.is_some() == next_roles.crowd
                    };
                    if !same(&base) {
                        let (next, chart) = match previous.iter().position(|(m, _)| same(m)) {
                            Some(i) => previous.remove(i).unwrap(),
                            None => prepare(job, next_roles.crowd)?,
                        };
                        previous.push_front((
                            std::mem::replace(&mut base, next),
                            std::mem::replace(&mut warm, chart),
                        ));
                        previous.truncate(PREVIOUS_OPENINGS);
                    }
                    if job != base.job && !base.try_configure_opening(&cases, job)? {
                        (base, warm) = prepare(job, next_roles.crowd)?;
                    }
                    roles = next_roles;
                    game = Game::new(&base, roles);
                    game.snapshot(Cursor::default(), Some(&warm))?
                }
            }
            Ok(cmd) => {
                let cursor = game.cursor();
                match game.accept(cmd) {
                    Ok(steps) => {
                        game.advance(steps)?;
                        game.snapshot(cursor, None)?
                    }
                    Err(e) => json!({"error": e.to_string()}).to_string(),
                }
            }
            Err(_) => json!({"error":"指令格式不正确"}).to_string(),
        };
        println!("{reply}");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::tests::job;
    use super::*;

    fn setup() -> (World, Player, Job) {
        let mut w = World::new(15);
        w.bar = Bar::new(START);
        (
            w,
            Player {
                retail: N,
                ..Default::default()
            },
            Job {
                capital: 100_000,
                ..job()
            },
        )
    }

    fn settle(w: &mut World, player: &mut Player, step: usize) {
        player.observe(w, step);
        w.book.tape.clear();
        w.audit();
        assert_eq!(w.a[0].pos, player.position);
        assert_eq!(
            w.a[0].ledger,
            player.fills.iter().map(|f| f.signed * f.price).sum::<i64>()
        );
    }

    #[test]
    fn passive_partial_obeys_time_priority_then_cancels_only_remainder() -> Result<()> {
        let (mut w, mut p, j) = setup();
        w.submit(1, 4, START, true, Reason::Normal);
        p.place(&w, j, 0, 7, START, true)?;
        p.submit(&mut w, 0, 0);
        w.submit(2, 2, START, true, Reason::Normal);
        w.submit(3, -6, START, false, Reason::Normal);
        settle(&mut w, &mut p, 0);
        assert_eq!((w.a[1].pos, w.a[0].pos, w.a[2].pos), (4, 2, 0));
        assert_eq!(p.fills.len(), 1);
        assert!(p.fills[0].passive);
        assert_eq!(p.open().unwrap().filled, 2);
        assert!(p.place(&w, j, 1, -3, START, false).is_err());
        p.cancel(&mut w, 1, Status::Canceled)?;
        assert_eq!(w.book.price_levels(Buy).next(), Some((START, 2, 1)));
        assert!(p.cancel(&mut w, 1, Status::Canceled).is_err());
        assert_eq!(p.net(&w), -1.);
        w.audit();
        Ok(())
    }

    #[test]
    fn one_limit_can_execute_actively_then_passively_in_the_same_slot() -> Result<()> {
        let (mut w, mut p, j) = setup();
        w.submit(1, -4, START, true, Reason::Normal);
        p.place(&w, j, 0, 7, START + 1, true)?;
        p.submit(&mut w, 0, 0);
        w.submit(2, -6, START, false, Reason::Normal);
        settle(&mut w, &mut p, 0);
        assert_eq!(p.orders[0].status, Status::Filled);
        assert_eq!(p.fills.len(), 2);
        assert!(!p.fills[0].passive && p.fills[1].passive);
        assert_eq!(p.orders[0].value, 7 * START + 3);
        assert_eq!(p.net(&w), 0.5);
        assert_eq!(
            p.chart.candles,
            vec![[START, START + 1, START, START + 1, 7]]
        );
        assert!(p.open().is_none());
        Ok(())
    }

    #[test]
    fn ioc_partial_reversal_and_flat_fees_use_actual_fills() -> Result<()> {
        let (mut w, mut p, j) = setup();
        w.submit(1, -4, START, true, Reason::Normal);
        w.submit(2, -5, START + 8, true, Reason::Normal);
        p.place(&w, j, 0, 10, START + 2, false)?;
        p.submit(&mut w, 0, 0);
        settle(&mut w, &mut p, 0);
        assert_eq!(p.orders[0].status, Status::Ioc);
        assert_eq!(p.orders[0].filled, 4);
        assert!(w.book.best(Buy).is_none());
        w.submit(3, 7, START + 2, true, Reason::Normal);
        p.place(&w, j, 1, -7, START + 1, false)?;
        p.submit(&mut w, 0, 1);
        settle(&mut w, &mut p, 1);
        assert_eq!(p.position, -3);
        assert_eq!(p.average, (START + 2) as f64);
        w.submit(4, -3, START + 1, true, Reason::Normal);
        p.place(&w, j, 2, 3, START + 1, false)?;
        p.submit(&mut w, 0, 2);
        settle(&mut w, &mut p, 2);
        assert_eq!((p.traded, p.position, p.average), (14, 0, 0.));
        assert_eq!(p.net(&w), 4.); // 4*2 + 3*1 gross, 14 half-ticks of fees.
        assert_eq!(p.account(&w, j)["realized"], 4.);
        Ok(())
    }

    #[test]
    fn margin_and_input_rejections_have_no_side_effects_and_never_block_reducing() -> Result<()> {
        let (mut w, mut p, mut j) = setup();
        j.capital = 1000;
        for (signed, limit) in [
            (1, START),
            (-1, START),
            (i64::MIN, START),
            (5, i64::MAX),
            (0, START),
        ] {
            assert!(p.place(&w, j, 0, signed, limit, true).is_err());
        }
        assert!(p.orders.is_empty());
        j.capital = 1001;
        w.submit(1, -1, START, true, Reason::Normal);
        p.place(&w, j, 0, 1, START, false)?;
        p.submit(&mut w, 0, 0);
        settle(&mut w, &mut p, 0);
        w.submit(2, 2, START - 10, true, Reason::Normal);
        w.submit(3, -1, START - 10, false, Reason::Normal);
        settle(&mut w, &mut p, 1);
        assert!(p.account(&w, j)["free"].as_f64().unwrap() < 0.);
        assert!(p.place(&w, j, 2, 1, START, true).is_err());
        p.place(&w, j, 2, -1, START - 10, false)?;
        p.submit(&mut w, 0, 2);
        settle(&mut w, &mut p, 2);
        assert_eq!(p.position, 0);
        assert_eq!(p.net(&w), -11.);
        Ok(())
    }
}
