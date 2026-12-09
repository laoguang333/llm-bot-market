//! One separate, finite account per fork. Signals see completed bars only.
use super::*;
use study::{Environment, Order};

#[cfg(test)]
const ID: usize = N + 1;
const CASH: i64 = 40000;
const MAX: i64 = 15;
pub const LENGTH: usize = 480;

#[derive(Clone, Copy, Debug, Serialize, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum Rule {
    Cross,
    Boll,
    Breakout,
    Trail,
    Random,
    Martingale,
    EqualAdd,
    DoubleAdd,
    Grid,
    TouchGrid,
    ShortGrid,
}
pub const RULES: [Rule; 11] = [
    Rule::Cross,
    Rule::Boll,
    Rule::Breakout,
    Rule::Trail,
    Rule::Random,
    Rule::Martingale,
    Rule::EqualAdd,
    Rule::DoubleAdd,
    Rule::Grid,
    Rule::TouchGrid,
    Rule::ShortGrid,
];

#[derive(Clone, Copy)]
pub enum Instruction {
    Target(i64),
    Grid(i64, i64, i64),
    Clear,
}
impl Instruction {
    pub fn execute(self, w: &mut World) {
        let pos = w.a[w.population + 1].pos;
        match self {
            Self::Grid(bid, ask, cap) => {
                // One lot per side, both cancelled before the next decision.
                if pos < cap && bid > 0 {
                    w.submit(w.population + 1, 1, bid, true, Reason::Normal);
                }
                if pos > -cap {
                    w.submit(w.population + 1, -1, ask.max(1), true, Reason::Normal);
                }
            }
            Self::Target(_) | Self::Clear => {
                let goal = if let Self::Target(x) = self { x } else { 0 };
                let n = goal - pos;
                if n != 0 {
                    w.submit(
                        w.population + 1,
                        n,
                        if n > 0 { i64::MAX } else { 1 },
                        false,
                        Reason::Normal,
                    );
                }
            }
        }
    }
}

#[derive(Default)]
pub(super) struct State {
    bet: i64,
    prior_net: i64,
    direction: i64,
    anchor: i64,
    best: i64,
    level: u32,
}
fn gross(w: &World) -> i64 {
    let a = &w.a[w.population + 1];
    a.pos * w.book.last - a.ledger
}
// Twice net P&L at the base fee of half a tick per lot and side.
pub(super) fn net2(w: &World) -> i64 {
    2 * gross(w) - w.trader_volume
}
pub(super) fn cap(w: &World) -> i64 {
    ((2 * CASH + net2(w)) / (2 * (w.book.last / 10).max(1))).clamp(0, MAX)
}
impl State {
    pub(super) fn new(anchor: i64) -> Self {
        Self {
            anchor,
            bet: 1,
            ..Default::default()
        }
    }
    pub(super) fn decide(
        &mut self,
        w: &World,
        rule: Rule,
        t: usize,
        u: i64,
        coin: i64,
    ) -> Instruction {
        use Rule::*;
        let p = w.book.last;
        let a = &w.a[w.population + 1];
        let pos = a.pos;
        let max = cap(w);
        let h = &w.history[w.history.len() - 21..];
        let mean = |n: usize| h[21 - n..].iter().map(|b| b.c as f64).sum::<f64>() / n as f64;
        let hi = h[..20].iter().map(|b| b.h).max().unwrap();
        let lo = h[..20].iter().map(|b| b.l).min().unwrap();
        let goal = match rule {
            Cross => match mean(5).total_cmp(&mean(20)) {
                std::cmp::Ordering::Greater => 1,
                std::cmp::Ordering::Less => -1,
                _ => pos,
            },
            Boll => {
                let m = mean(20);
                let sd =
                    (h[1..].iter().map(|b| (b.c as f64 - m).powi(2)).sum::<f64>() / 20.).sqrt();
                let d = p as f64 - m;
                if pos != 0 && d * pos as f64 >= 0. {
                    0
                } else if d.abs() > 2. * sd {
                    -(d.signum() as i64)
                } else {
                    pos
                }
            }
            Breakout | Trail => {
                if pos == 0 || (p - self.best) * pos > 0 {
                    self.best = p;
                }
                if rule == Trail && (self.best - p) * pos >= 4 * u {
                    0
                } else if p > hi {
                    self.best = p;
                    1
                } else if p < lo {
                    self.best = p;
                    -1
                } else {
                    pos
                }
            }
            Random | Martingale => {
                if t % 10 == 9 {
                    return Instruction::Clear;
                }
                if t.is_multiple_of(10) {
                    if pos != 0 {
                        self.direction = 0;
                        return Instruction::Clear;
                    }
                    let now = net2(w);
                    self.bet = if rule == Martingale && now < self.prior_net && self.bet < 8 {
                        self.bet * 2
                    } else {
                        1
                    };
                    debug_assert!(coin == -1 || coin == 1);
                    self.direction = coin;
                    self.prior_net = now;
                }
                self.direction * self.bet
            }
            EqualAdd | DoubleAdd => {
                if pos == 0 {
                    self.level = 0;
                    self.anchor = p;
                    let drift = p - h[15].c;
                    if drift.abs() >= u {
                        -drift.signum()
                    } else {
                        0
                    }
                } else {
                    let adverse = (self.anchor - p) * pos.signum();
                    if a.pnl(p) >= u as f32 || adverse >= 8 * u {
                        return Instruction::Clear;
                    }
                    self.level = self.level.max((adverse.max(0) / (2 * u)) as u32);
                    pos.signum()
                        * if rule == DoubleAdd {
                            (2_i64 << self.level) - 1
                        } else {
                            1 + self.level as i64
                        }
                }
            }
            Grid | ShortGrid | TouchGrid => {
                let center = self.anchor - pos * 2 * u;
                let (bid, ask) = (center - 2 * u, center + 2 * u);
                if rule != TouchGrid {
                    return Instruction::Grid(bid, ask, max);
                }
                pos + i64::from(p <= bid) - i64::from(p >= ask)
            }
        };
        Instruction::Target(goal.clamp(-max, max))
    }
}

#[derive(Serialize)]
pub struct ResultRow {
    rule: Rule,
    gross: i64,
    volume: i64,
    passive: i64,
    far_passive: i64,
    whale_entry: i64,
    whale_end: i64,
    drawdown2: i64,
    peak_lots: i64,
    residual: i64,
    margin: bool,
    // Per-minute close, position, gross P&L and cumulative volume, for audit.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    path: Vec<[i64; 4]>,
}
pub fn cancel_grid(w: &mut World) {
    let ids: Vec<_> = w
        .book
        .resting_orders()
        .filter(|o| o.account as usize == w.population + 1)
        .map(|o| o.id)
        .collect();
    for id in ids {
        w.book.cancel(id);
    }
    w.grid_expiry = 0;
}
pub fn play(
    env: &Environment,
    base: &World,
    rule: Rule,
    shock: i64,
    coins: &[i64],
    trace: bool,
) -> ResultRow {
    let mut w = base.branch();
    w.a.push(Account::default());
    let mut s = State::new(w.book.last);
    let (mut peak, mut dd, mut lots, mut margin) = (0, 0, 0, false);
    let mut path = vec![];
    let mut entry = 0;
    for (t, &coin) in coins.iter().enumerate() {
        margin |= w.a[w.population + 1].pos.abs() > cap(&w) || 2 * CASH + net2(&w) <= 0;
        let action = if margin || t >= LENGTH - 5 {
            Instruction::Clear
        } else {
            s.decide(&w, rule, t, env.brain.unit as i64, coin)
        };
        let whale = match t {
            120..130 => 30 * shock,
            300..310 => -w.a[0].pos.signum() * w.a[0].pos.abs().min(30),
            _ => 0,
        };
        if rule == Rule::ShortGrid && matches!(action, Instruction::Grid(..)) {
            w.grid_expiry = w.clock + 1 + LIFE;
        }
        env.step(&mut w, Order::Trader(action, whale));
        if t == 129 {
            entry = w.a[0].pos;
        }
        if matches!(action, Instruction::Grid(..)) {
            cancel_grid(&mut w);
        }
        let net = net2(&w);
        peak = peak.max(net);
        dd = dd.max(peak - net);
        lots = lots.max(w.a[w.population + 1].pos.abs());
        if trace {
            path.push([
                w.book.last,
                w.a[w.population + 1].pos,
                gross(&w),
                w.trader_volume,
            ]);
        }
    }
    w.audit();
    assert!(lots <= MAX);
    ResultRow {
        rule,
        gross: gross(&w),
        volume: w.trader_volume,
        passive: w.trader_passive,
        far_passive: w.far_passive,
        whale_entry: entry,
        whale_end: w.a[0].pos,
        drawdown2: dd,
        peak_lots: lots,
        residual: w.a[w.population + 1].pos,
        margin,
        path,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn start() -> World {
        let mut w = World::new(52);
        w.a.push(Account::default());
        w.history = vec![Bar::new(START); 21];
        w.bar = Bar::new(START);
        w
    }

    #[test]
    fn grid_queue_and_both_sides_book_actual_fills() {
        let mut w = start();
        w.submit(1, 1, START - 8, true, Reason::Normal);
        Instruction::Grid(START - 8, START + 8, MAX).execute(&mut w);
        w.submit(2, -1, START - 8, false, Reason::Normal);
        assert_eq!(w.a[ID].pos, 0);
        w.submit(2, -1, START - 8, false, Reason::Normal);
        assert_eq!(w.a[ID].pos, 1);
        w.submit(3, 1, START + 8, false, Reason::Normal);
        assert_eq!(
            (
                w.trader_volume,
                w.trader_passive,
                w.a[ID].pos,
                gross(&w),
                net2(&w)
            ),
            (2, 2, 0, 16, 30)
        );
        w.audit();
    }
    #[test]
    fn loss_doubles_until_cap_then_resets_and_flatten_cannot_invent_liquidity() {
        let mut w = start();
        let mut s = State::default();
        for (i, expected) in [1, 2, 4, 8, 1].into_iter().enumerate() {
            w.a[ID].ledger = i as i64;
            assert!(
                matches!(s.decide(&w,Rule::Martingale,i*10,4,1),Instruction::Target(n) if n==expected)
            );
        }
        w.a[ID].ledger = 0;
        w.submit(1, -4, START, true, Reason::Normal);
        Instruction::Target(8).execute(&mut w);
        Instruction::Clear.execute(&mut w);
        assert_eq!(w.a[ID].pos, 4);
        w.submit(2, 3, START - 2, true, Reason::Normal);
        Instruction::Clear.execute(&mut w);
        assert_eq!((w.a[ID].pos, gross(&w), w.trader_volume), (1, -8, 7));
        w.audit();
    }
    #[test]
    fn averaging_uses_losing_side_and_has_a_finite_limit() {
        for sign in [1, -1] {
            let mut w = start();
            w.a[ID].fill(sign, START, 1);
            let mut s = State {
                anchor: START,
                ..Default::default()
            };
            for (i, n) in [1, 3, 7, 15].into_iter().enumerate() {
                w.book.last = START - 8 * sign * i as i64;
                assert!(
                    matches!(s.decide(&w,Rule::DoubleAdd,1,4,1),Instruction::Target(q) if q==sign*n)
                );
            }
            w.book.last = START - 32 * sign;
            assert!(matches!(
                s.decide(&w, Rule::DoubleAdd, 1, 4, 1),
                Instruction::Clear
            ));
        }
    }
}
