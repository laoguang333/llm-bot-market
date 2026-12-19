//! Experimental L1 makers and state-dependent execution for the two-line study.
//! Only makers see public quotes. Neither strategy receives a pulse clock.
use super::*;
use resilience::bucket;

#[derive(Default, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Exit {
    #[default]
    Off,
    Fitted,
    Behavioral,
}

#[derive(Default, Clone, Copy, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
pub(super) struct Plan {
    pub(super) makers_per_4000: usize,
    pub(super) constant_risk: bool,
    stagger: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub(super) split_check: bool,
    budget_pct: u32,
    exit: Exit,
}

impl Plan {
    pub(super) fn validate(self) -> Result<()> {
        ensure!(
            !self.split_check || (self.makers_per_4000 == 0 && self.exit == Exit::Behavioral),
            "split probe isolates ordinary behavioral accounts"
        );
        ensure!(
            self.makers_per_4000 <= 8
                && self.budget_pct <= 100
                && (!(self.constant_risk || self.stagger) || self.makers_per_4000 > 0),
            "invalid maker or budget cohort"
        );
        Ok(())
    }

    pub(super) fn has_response(self) -> bool {
        self.exit != Exit::Off
    }

    pub(super) fn probe_entries(self) -> bool {
        self.stagger && self.makers_per_4000 > 0
    }
}

#[derive(Deserialize)]
struct Head<const D: usize> {
    bias_rate: f32,
    #[serde(bound(deserialize = "[f32; D]: Deserialize<'de>"))]
    weights: [f32; D],
}

impl<const D: usize> Head<D> {
    fn valid(&self) -> bool {
        (0.0..1.).contains(&self.bias_rate)
            && self.weights.iter().all(|w| w.is_finite() && w.abs() < 100.)
    }

    fn predict(&self, x: [f32; D]) -> f32 {
        let z: f32 = self.weights.iter().zip(x).map(|(w, v)| w * v).sum();
        1. / (1. + (-z).exp())
    }
}

#[derive(Deserialize)]
pub(super) struct Weights {
    version: u32,
    code: String,
    unit: f32,
    book: Head<8>,
    close: Head<9>,
}

impl Weights {
    pub(super) fn load(dir: &Path, code: &str, unit: f32) -> Result<Self> {
        let model: Self = serde_json::from_slice(&fs::read(dir.join(format!("{code}.json")))?)?;
        ensure!(
            model.code == code
                && model.unit == unit
                && model.version == 1
                && model.book.valid()
                && model.close.valid(),
            "invalid flow heads"
        );
        Ok(model)
    }

    fn risk(&self, bid: i64, ask: i64, bq: i64, aq: i64, last: i64, sign: i64) -> f32 {
        let skew = (sign * (bq - aq)) as f32 / (bq + aq) as f32;
        let loc = ((sign * (2 * last - bid - ask)) as f32 / (ask - bid) as f32).clamp(-1., 1.);
        let (own, other) = if sign > 0 { (bq, aq) } else { (aq, bq) };
        let thin = 10. / (10 + own) as f32;
        let wide = 1. - 1. / (ask - bid) as f32;
        self.book.predict([
            1.,
            skew,
            loc,
            thin,
            10. / (10 + other) as f32,
            wide,
            thin * loc,
            skew * wide,
        ])
    }
}

// An account has at most one outstanding order, which is cancelled before its
// next decision. Its net change since the last decision includes both immediate
// and resting fills. Closing inventory does not restore the opening allowance.
#[derive(Default, Clone, Copy)]
struct Allowance {
    before: i64,
    until: [usize; 2],
    remaining: [i64; 2],
}

impl Allowance {
    fn settle(&mut self, pos: i64) {
        let change = pos - self.before;
        let j = usize::from(change < 0);
        let opened = (change.abs() - (-change.signum() * self.before).max(0)).max(0);
        self.remaining[j] = (self.remaining[j] - opened).max(0);
        self.before = pos;
    }

    fn limit(&mut self, id: usize, t: usize, pos: i64, sign: i64, qty: i64) -> i64 {
        let closing = (-pos * sign).max(0);
        if qty <= closing {
            return qty;
        }
        let j = usize::from(sign < 0);
        if t >= self.until[j] {
            let draw = bucket(id, bucket(t, 3191));
            self.until[j] = t + [10, 20, 40, 60][draw as usize % 4];
            self.remaining[j] = 3 + i64::from((draw >> 8) % 8);
        }
        qty.min(closing + self.remaining[j])
    }
}

// Move probability mass only between waiting and a reduction. When the
// original draw would have opened or added, it still can. An extra exit
// can never reverse a position.
fn adjust(prob: [f32; 3], u: f32, sampled: i64, pos: i64, delta: f32) -> Option<i64> {
    let (v, p) = if pos > 0 {
        (u, prob[0])
    } else {
        (1. - u, prob[2])
    };
    if delta > 0. && sampled == 0 && v < p + delta {
        return Some(-pos.signum() * ((pos.abs() + 2) / 3).min(3));
    }
    if delta < 0. && sampled == -pos.signum() && v >= p + delta {
        return Some(0);
    }
    None
}

/// All customers see the same completed closes. Precompute the best long
/// and short excursion (in ticks) for each possible age, once per minute.
/// No private cost, entry time, quantity, or decision enters this table.
#[derive(Clone, Default)]
struct Excursions([[i64; 2]; 17]);

impl Excursions {
    fn update(&mut self, history: &[Bar]) {
        let px = history.last().unwrap().c;
        let mut best = [0_i64; 2];
        for (row, bar) in self.0.iter_mut().zip(history.iter().rev()) {
            best = [best[0].max(bar.c - px), best[1].max(px - bar.c)];
            *row = best;
        }
    }

    fn best(&self, side: i64, age: usize) -> i64 {
        self.0[age.min(16)][usize::from(side < 0)]
    }
}

fn exposure(a: &Account, h: &[Bar], unit: f32, excursions: &Excursions) -> [f32; 9] {
    let last = h.len() - 1;
    let age = (last + 1 - a.entered).min(16);
    let side = a.pos.signum() as f32;
    let px = h[last].c;
    let pnl = a.pnl(px) / unit;
    let best = excursions.best(a.pos, last - a.entered) as f32 / unit;
    let back = if last + 1 - a.entered <= 16 {
        best.max(-pnl)
    } else {
        best
    };
    let move_now = side * (px - h[last - 1].c) as f32 / unit;
    let win = (pnl / 6.).clamp(0., 1.);
    let loss = (-pnl / 6.).clamp(0., 1.);
    let fade = (back / 6.).clamp(0., 1.);
    let shock = (-move_now / 2.).clamp(0., 1.);
    let bounce = (move_now / 2.).clamp(0., 1.);
    [
        1.,
        shock,
        bounce,
        age as f32 / 16.,
        win,
        loss,
        fade,
        shock * loss,
        fade * win,
    ]
}

#[derive(Clone, Copy)]
pub(super) enum Suppress {
    Neither,
    Both,
    TreatedLong,
    Long,
    Short,
}

impl Suppress {
    fn matches(self, i: usize, pos: i64) -> bool {
        match self {
            Self::Neither => false,
            Self::Both => true,
            Self::TreatedLong => pos > 0 && Spillover::treated(i),
            Self::Long => pos > 0,
            Self::Short => pos < 0,
        }
    }
}

#[derive(Clone)]
pub(super) struct State {
    pub(super) plan: Plan,
    pub(super) suppress: Suppress,
    pub(super) pause_entries: bool,
    budgets: Vec<Allowance>,
    excursions: Excursions,
    held: Vec<usize>,
    noise: ChaCha8Rng,
    pub(super) clipped: i64,
    pub(super) paused: i64,
}

impl State {
    pub(super) fn new(plan: Plan, config: Job5) -> Self {
        Self {
            plan,
            suppress: Suppress::Neither,
            pause_entries: false,
            excursions: Excursions::default(),
            budgets: if plan.budget_pct > 0 {
                vec![Allowance::default(); config.population + 1]
            } else {
                vec![]
            },
            held: vec![0; plan.makers_per_4000 * config.population / N],
            noise: ChaCha8Rng::seed_from_u64(config.seed ^ 0xab8a91bd2a0d9111),
            clipped: 0,
            paused: 0,
        }
    }

    pub(super) fn prepare_exits(&mut self, history: &[Bar]) {
        if self.plan.has_response() {
            self.excursions.update(history);
        }
    }

    pub(super) fn makers(&self) -> usize {
        self.held.len()
    }

    pub(super) fn settle(&mut self, i: usize, pos: i64) {
        if !self.budgets.is_empty() {
            self.budgets[i].settle(pos);
        }
    }

    pub(super) fn limit(&mut self, i: usize, t: usize, pos: i64, sign: i64, qty: i64) -> i64 {
        if self.plan.budget_pct == 0 || bucket(i, 991) % 100 >= self.plan.budget_pct {
            return qty;
        }
        let allowed = self.budgets[i].limit(i, t, pos, sign, qty);
        self.clipped += qty - allowed;
        allowed
    }

    #[allow(clippy::too_many_arguments)]
    pub(super) fn response(
        &mut self,
        i: usize,
        a: &Account,
        h: &[Bar],
        m: &Model,
        prob: [f32; 3],
        u: f32,
        sampled: i64,
    ) -> Option<i64> {
        if !self.plan.has_response()
            || a.pos == 0
            || h.len() < 2
            || a.entered >= h.len()
            || sampled == a.pos.signum()
        {
            return None;
        }
        let x = exposure(a, h, m.unit, &self.excursions);
        if x[5] > 0. && self.suppress.matches(i, a.pos) {
            return None;
        }
        let delta = match self.plan.exit {
            Exit::Off => return None,
            Exit::Fitted => {
                let head = &m.flow.as_ref().unwrap().close;
                head.predict(x) - head.bias_rate
            }
            // A deliberately separate hypothesis. No psychology labels in L1.
            Exit::Behavioral => {
                let [_, shock, _, _, win, loss, fade, _, _] = x;
                0.045 * win + 0.08 * win * fade - 0.04 * loss + 0.18 * loss * shock
            }
        };
        let sensitivity = 0.5 + (bucket(i, 7123) % 101) as f32 / 100.;
        let action = adjust(
            prob,
            u,
            sampled,
            a.pos,
            (delta * sensitivity).clamp(-0.10, 0.10),
        );
        if action == Some(0) {
            self.paused += 1;
        }
        action
    }

    // A separate RNG, account range and 2-second refresh. Retail lotteries,
    // resting-order lifetimes, and position limits are untouched.
    pub(super) fn groups(&self) -> usize {
        if self.makers() == 0 {
            0
        } else if self.plan.stagger {
            5
        } else {
            1
        }
    }

    pub(super) fn quote(&mut self, w: &mut World, m: &Model, group: usize) {
        let groups = self.groups();
        let lo = group * self.makers() / groups;
        let hi = (group + 1) * self.makers() / groups;
        let count = hi - lo;
        if count == 0 {
            return;
        }
        let first = w.population + 1 - self.makers();
        for a in &mut w.a[first + lo..first + hi] {
            if a.order != 0 {
                w.book.cancel(std::mem::take(&mut a.order));
            }
        }
        let levels = w
            .book
            .price_levels(Buy)
            .next_back()
            .zip(w.book.price_levels(Sell).next());
        let model = m.flow.as_ref().unwrap();
        let risks = levels.map(|((bid, bq, _), (ask, aq, _))| {
            if self.plan.constant_risk {
                [model.book.bias_rate; 2]
            } else {
                [1, -1].map(|s| model.risk(bid, ask, bq, aq, w.book.last, s))
            }
        });
        // Rotate time priority each round. A flat account can join one side.
        // Once filled it only unwinds, including after partial passive fills.
        let start = self.noise.gen::<u32>() as usize % count;
        for offset in 0..count {
            let k = lo + (offset + start) % count;
            let i = first + k;
            let bits: u32 = self.noise.gen();
            let a = &w.a[i];
            let pos = a.pos;
            let last = w.book.last;
            let cap = ((40000 + last * pos - a.ledger) / (last / 10).max(1)).clamp(0, 36);
            self.held[k] = if pos == 0 { 0 } else { self.held[k] + 1 };
            if pos.abs() > cap {
                w.submit(
                    i,
                    -pos,
                    if pos > 0 { 1 } else { i64::MAX },
                    false,
                    Reason::Margin,
                );
                continue;
            }
            let (Some(((bid, _, _), (ask, _, _))), Some(risk)) = (levels, risks) else {
                continue;
            };
            let side = if pos != 0 {
                -pos.signum()
            } else if bits & 1 == 0 {
                1
            } else {
                -1
            };
            let qty = if pos == 0 {
                if self.pause_entries
                    || (bits >> 8) as f32 / 16777216. < risk[usize::from(side < 0)]
                {
                    continue;
                }
                (1 + i64::from(((bits >> 1) & 127) % 3)).min(cap)
            } else {
                pos.abs()
            };
            if qty == 0 {
                continue;
            }
            let patience = 3 + bucket(i, 671) as usize % 6;
            let cross = pos != 0
                && self.held[k] >= patience
                && (a.pnl(last) < 0. || self.held[k] >= 2 * patience);
            let limit = if (side > 0) ^ cross { bid } else { ask };
            w.submit(i, side * qty, limit, !cross, Reason::Normal);
        }
    }
}

impl Spillover {
    pub(crate) fn treated(i: usize) -> bool {
        bucket(i, 102167).is_multiple_of(2)
    }
}

// The hashed cohort isolates spillovers. Compare both sides separately too.
pub(super) fn split_probe(base: &Simulation) -> [Vec<[i64; 8]>; 4] {
    [
        Suppress::Neither,
        Suppress::TreatedLong,
        Suppress::Long,
        Suppress::Short,
    ]
    .map(|mode| {
        let mut branch = base.fork();
        branch.flow.as_mut().unwrap().suppress = mode;
        branch.w.measured.as_mut().unwrap().spillover = Some(Spillover::default());
        let mut result = Vec::with_capacity(20);
        for _ in 0..20 {
            let row = branch.step(0);
            let s = std::mem::take(
                branch
                    .w
                    .measured
                    .as_mut()
                    .unwrap()
                    .spillover
                    .as_mut()
                    .unwrap(),
            );
            result.push([
                row[3],
                s.lost[0],
                s.lost[1],
                s.sold[0],
                s.sold[1],
                s.guarded[0],
                s.guarded[1],
                s.covered_loss,
            ]);
        }
        branch.w.audit();
        result
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paired_probes_switch_only_the_designated_traders() {
        let mut treated = 0;
        for id in 1..=N {
            assert!(!Suppress::TreatedLong.matches(id, -1));
            assert_eq!(Suppress::TreatedLong.matches(id, 1), Spillover::treated(id));
            treated += usize::from(Spillover::treated(id));
            for pos in [-2, 2] {
                assert!(Suppress::Both.matches(id, pos));
                assert!(!Suppress::Neither.matches(id, pos));
                assert_eq!(Suppress::Long.matches(id, pos), pos > 0);
                assert_eq!(Suppress::Short.matches(id, pos), pos < 0);
            }
        }
        assert!((1800..2200).contains(&treated));
    }

    #[test]
    fn fills_not_submissions_consume_directional_allowance() {
        for sign in [-1, 1] {
            let mut b = Allowance::default();
            b.settle(0);
            let total = b.limit(5, 1, 0, sign, 20);
            assert!((3..=10).contains(&total));
            // Expired unfilled. Then fill two and close them. No reset.
            b.settle(0);
            assert_eq!(b.limit(5, 2, 0, sign, 20), total);
            b.settle(2 * sign);
            assert_eq!(b.limit(5, 3, 2 * sign, sign, 20), total - 2);
            assert_eq!(b.limit(5, 3, 2 * sign, -sign, 2), 2);
            b.settle(0);
            assert_eq!(b.limit(5, 4, 0, sign, 20), total - 2);
            b.settle((total - 2) * sign);
            assert_eq!(b.limit(5, 5, b.before, sign, 1), 0);
            let other = b.limit(5, 5, b.before, -sign, 24) - b.before.abs();
            b.settle(-sign);
            assert_eq!(b.limit(5, 6, -sign, -sign, 20), other - 1);
            assert_eq!(b.limit(5, 7, -sign, sign, 20), 1);
            assert!(b.limit(5, 62, -sign, sign, 20) >= 4);
        }
    }

    #[test]
    fn adjustments_only_reduce_or_wait_and_have_a_mirror() {
        let p = [0.25, 0.5, 0.25];
        for side in [-1, 1] {
            let u = |v: f32| if side > 0 { v } else { 1. - v };
            assert_eq!(adjust(p, u(0.28), 0, side, 0.05), Some(-side));
            assert_eq!(adjust(p, u(0.28), 0, 30 * side, 0.05), Some(-3 * side));
            assert_eq!(adjust(p, u(0.24), -side, side, -0.05), Some(0));
            assert_eq!(adjust(p, u(0.24), -side, side, 0.), None);
            assert_eq!(adjust(p, u(0.82), side, side, 0.1), None);
        }
    }

    #[test]
    fn shared_excursions_match_each_personal_lookback() {
        let mut table = Excursions::default();
        let bars: Vec<_> = (0..80).map(|i| Bar::new(START + i * 37 % 53)).collect();
        for end in 1..=bars.len() {
            let h = &bars[..end];
            table.update(h);
            let last = end - 1;
            for entry in 0..end {
                for side in [-1, 1] {
                    let expected = h[entry.max(last.saturating_sub(16))..]
                        .iter()
                        .map(|b| side * (b.c - h[last].c))
                        .max()
                        .unwrap();
                    assert_eq!(table.best(side, last - entry), expected);
                }
            }
        }
    }

    #[test]
    fn python_fixtures_l1_cost_and_giveback() {
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-flow"
        ));
        let model = Weights::load(dir, "v", 4.).unwrap();
        assert!((model.risk(100, 102, 25, 75, 100, 1) - 0.2823695).abs() < 1e-6);
        assert!((model.risk(100, 102, 75, 25, 102, -1) - 0.2823695).abs() < 1e-6);
        for side in [-1, 1] {
            let a = Account {
                pos: 3 * side,
                avg: START as f32,
                entered: 2,
                ..Default::default()
            };
            let history = [80, 0, 6, 5, 4].map(|d| Bar::new(START + side * d));
            let mut table = Excursions::default();
            table.update(&history);
            let x = exposure(&a, &history, 4., &table);
            assert_eq!(x[1], 0.125);
            assert_eq!(x[3], 3. / 16.);
            assert_eq!(x[4], 1. / 6.);
            assert_eq!(x[6], 0.5 / 6.);
            assert!((model.close.predict(x) - 0.47126094).abs() < 1e-6);
        }
    }

    #[test]
    fn maker_tape_separates_voluntary_losses_and_margin_calls() {
        let mut w = World::new(4123);
        w.bar = Bar::new(START);
        w.measured = Some(AcceptanceFlow {
            makers: Some(MakerFills {
                retail: N - 1,
                ..Default::default()
            }),
            ..Default::default()
        });
        w.submit(N, -3, START, true, Reason::Normal);
        w.submit(0, 1, i64::MAX, false, Reason::Normal);
        w.submit(1, 2, i64::MAX, false, Reason::Normal);
        w.submit(2, 5, START - 1, true, Reason::Normal);
        w.submit(1, -1, 1, false, Reason::Guard);
        w.submit(1, -1, 1, false, Reason::Margin);
        w.submit(3, -3, START, true, Reason::Normal);
        w.submit(N, 3, i64::MAX, false, Reason::Normal);
        let f = w.measured.as_ref().unwrap().makers.as_ref().unwrap();
        assert_eq!(f.lots, [0, 3, 3, 0, 1]);
        assert_eq!(f.retail_loss, [0, 1]);
        w.audit();
    }
}
