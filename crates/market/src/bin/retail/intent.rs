//! Private reservation prices, desired exposure, and matched experimental paths.
use super::*;
use serde_json::Value;

#[derive(Clone, Copy, Debug, Default, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Mode {
    #[default]
    Original,
    LineBudget,
    Price,
    Target,
    Both,
    Mixed,
    MixedTarget,
}

impl Mode {
    pub(super) fn account(self, i: usize) -> Self {
        if !matches!(self, Self::Mixed | Self::MixedTarget) {
            return self;
        }
        // Each 600-account block covers the period and forecast combinations.
        let j = i - 1;
        let offset = ((j % 600) as u32).wrapping_mul(0x9e3779b9) >> 30;
        let group = (j / 600 + offset as usize) % 4;
        if self == Self::MixedTarget {
            [Self::Original, Self::Original, Self::Target, Self::Target][group]
        } else {
            [Self::Original, Self::Price, Self::Target, Self::Both][group]
        }
    }
    pub(super) fn has_price(self) -> bool {
        matches!(self, Self::Price | Self::Both)
    }
    pub(super) fn has_target(self) -> bool {
        matches!(self, Self::Target | Self::Both)
    }
    pub(super) fn price_memory(self, population: usize) -> Vec<PriceMemo> {
        if self.has_price() || self == Self::Mixed {
            vec![PriceMemo::default(); population + 1]
        } else {
            Vec::new()
        }
    }
}

#[derive(Clone, Copy, Default)]
pub(super) struct PriceMemo {
    next_review: usize,
    price: i64,
}

impl PriceMemo {
    pub(super) fn fair(
        &mut self,
        i: usize,
        period: usize,
        history: &[Bar],
        opinion: f32,
        unit: f32,
    ) -> i64 {
        let now = history.len() - 1;
        if self.price == 0 || now >= self.next_review {
            let horizon = (period * (1 + (i / 5) % 3)).clamp(2, 60);
            let age = (now + i % horizon) % horizon;
            let anchor = history[now.saturating_sub(age)].c;
            // 0.06 is the existing cross-model direction calibration scale.
            let edge = (opinion / 0.06).tanh() * unit * (period as f32).sqrt();
            self.price = (anchor + edge.round() as i64).max(1);
            self.next_review = now + horizon - age;
        }
        self.price
    }
}

pub(super) fn target(i: usize, capacity: i64, opinion: f32) -> i64 {
    let budget = [6, 12, 18, 24][(i / 5) % 4];
    ((opinion / 0.06).tanh() * budget.min(capacity) as f32).round() as i64
}

pub(super) fn path(base: &Simulation, q: i64, rounds: usize) -> Value {
    let mut sim = base.fork();
    let mut bars = vec![];
    let mut supports = vec![];
    let mut decisions = vec![];
    let mut mid_closes = vec![];
    let mut inventory = 0;
    let mut depth = 0;
    let duration = if rounds == 0 {
        480
    } else {
        60 + rounds * 50 + 60
    };
    for t in 0..duration {
        let cycle = t.saturating_sub(60usize);
        let k = cycle / 50;
        let m = cycle % 50;
        let active = t >= 60 && k < rounds;
        if active && m == 0 {
            inventory = sim.w.a[0].pos;
        }
        if active && m == 30 {
            let stop = sim.w.book.last;
            depth = sim
                .w
                .book
                .resting_orders()
                .filter(|o| o.side == Buy && o.account != 0 && o.price < stop)
                .map(|o| o.qty)
                .sum::<i64>();
            sim.w.measured.as_mut().unwrap().support = Some(PullbackBids {
                stop,
                last_order: sim.w.seq,
                ..Default::default()
            });
        }
        let due = if active && m < 30 {
            inventory + q * (m as i64 + 1) / 30 - sim.w.a[0].pos
        } else {
            0
        };
        bars.push(sim.step(due));
        if sim.config.line_quotes.is_some() {
            mid_closes.push(sim.stats.last_mid_twice);
        }
        let stats = &mut sim.stats;
        decisions.push([
            std::mem::take(&mut stats.target_active),
            std::mem::take(&mut stats.target_satisfied),
            std::mem::take(&mut stats.bull_long_sold),
            std::mem::take(&mut stats.bear_short_bought),
        ]);
        let f = sim.w.measured.as_mut().unwrap();
        f.quotes.clear();
        if active && m == 49 {
            let support = f.support.take().unwrap();
            assert!(support.old_fills <= depth);
            assert_eq!(
                support.old_fills + support.new_fills,
                support.open_longs + support.cover_shorts
            );
            supports.push([
                depth,
                support.old_fills,
                support.new_fills,
                support.open_longs,
                support.cover_shorts,
            ]);
        }
    }
    sim.w.audit();
    let mut result = json!({"rounds":rounds,"bars":bars,"support":supports,"decisions":decisions});
    if sim.config.line_quotes.is_some() {
        result["mid_close_twice"] = json!(mid_closes);
        let s = &sim.stats;
        assert_eq!(s.quote_distances.iter().sum::<i64>(), s.limit);
        result["orders"] = json!({"market":s.market,"limit":s.limit,"market_filled":s.market_filled,
            "limit_crossed":s.limit_crossed, "posted":s.posted, "distances":s.quote_distances,
            "through":s.quote_through});
    }
    result
}

pub(super) fn suite(base: &Simulation, q: i64, modes: &[Mode]) -> Value {
    let mut arms = vec![];
    for &mode in modes {
        let mut sim = base.fork();
        sim.config.execution = mode;
        sim.prices = mode.price_memory(sim.w.population);
        for _ in 0..240 {
            sim.step(0);
            sim.w.measured.as_mut().unwrap().quotes.clear();
        }
        let paths = [0, 1, 2, 3].map(|rounds| path(&sim, q, rounds));
        let grid = acceptance::evaluate_rule(&sim, strategies::Rule::Grid, &[0; 480]);
        arms.push(json!({"mode":mode,"paths":paths,"grid":grid}));
    }
    json!({"job":base.config,"arms":arms})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn mixture_assignments_keep_the_same_target_cohort_when_prices_are_removed() {
        let mut counts = [0usize; 4];
        for i in 1..=2400 {
            let m = Mode::Mixed.account(i);
            let without_price = Mode::MixedTarget.account(i);
            assert_eq!(m.has_target(), without_price.has_target());
            assert!(!without_price.has_price());
            counts[usize::from(m.has_price()) + 2 * usize::from(m.has_target())] += 1;
        }
        assert_eq!(counts, [600; 4]);
    }
    #[test]
    fn pullback_bids_attribute_old_and_new_fills_and_short_covering() {
        let mut w = World::new(17);
        w.bar = Bar::new(START);
        w.submit(1, -2, START, true, Reason::Normal);
        w.submit(2, 2, i64::MAX, false, Reason::Normal);
        w.submit(1, 3, START - 2, true, Reason::Normal);
        w.measured = Some(AcceptanceFlow {
            support: Some(PullbackBids {
                stop: START,
                last_order: w.seq,
                ..Default::default()
            }),
            ..Default::default()
        });
        w.submit(3, 1, START - 3, true, Reason::Normal);
        w.submit(4, -4, 1, false, Reason::Normal);
        let s = w.measured.as_ref().unwrap().support.as_ref().unwrap();
        assert_eq!(
            (s.old_fills, s.new_fills, s.open_longs, s.cover_shorts),
            (3, 1, 2, 2)
        );
        w.audit();
    }
    #[test]
    fn value_persists_until_review_and_negative_view_is_symmetric() {
        let mut h = vec![Bar::new(100); 8];
        let mut a = PriceMemo::default();
        let mut b = PriceMemo::default();
        let up = a.fair(1, 5, &h, 0.06, 4.);
        assert_eq!(up - 100, 100 - b.fair(1, 5, &h, -0.06, 4.));
        h.push(Bar::new(130));
        assert_eq!(a.fair(1, 5, &h, -0.06, 4.), up);
        h.push(Bar::new(130));
        assert!(a.fair(1, 5, &h, -0.06, 4.) > up);
    }
    #[test]
    fn target_is_bounded_and_existing_position_can_exceed_a_bullish_goal() {
        let goal = target(5, 36, 0.06);
        assert!(goal > 0 && goal < 12);
        assert_eq!(goal, -target(5, 36, -0.06));
        assert_eq!(target(5, 2, 1.), 2);
        assert!(goal - 12 < 0);
        assert_eq!(goal - target(5, 36, 0.06), 0);
    }
}
