//! Each research condition starts with the same warmed accounts and FIFO queues.
use super::*;
use serde_json::{json, Value};

impl<'a> Simulation<'a> {
    fn fork(&self) -> Self {
        let mut w = self.w.branch();
        w.audit();
        w.measured = Some(AcceptanceFlow::default());
        Self {
            w,
            model: self.model,
            activity: self.activity,
            config: self.config,
            signals: self.signals.clone(),
            noise: self.noise.clone(),
            queue: self.queue.clone(),
            stats: Stats::default(),
            samples: vec![],
            elapsed: self.elapsed,
        }
    }
}
const PERIOD: usize = 50;
const PUSH: usize = 30;
const START_AT: usize = 60;

fn market(base: &Simulation, dose: i64) -> Value {
    let mut sim = base.fork();
    let mut bars = vec![];
    let mut flows = vec![];
    let mut order_start = 0;
    let mut samples = vec![];
    let mut phase_flow = vec![];
    for t in 0usize..480 {
        let cycle = t.saturating_sub(START_AT);
        let offset = cycle % PERIOD;
        let in_waves = (START_AT..START_AT + 3 * PERIOD).contains(&t);
        if in_waves && (offset == 0 || offset == PUSH) {
            let f = sim.w.measured.as_mut().unwrap();
            f.entrants.clear();
            f.closed_longs = 0;
            f.profitable_longs = 0;
            if offset == 0 {
                order_start = sim.w.a[0].pos;
            }
        }
        let before = sim.w.a[0].pos;
        let due = if in_waves && offset < PUSH {
            order_start + dose * (offset + 1) as i64 / PUSH as i64 - before
        } else if t >= START_AT + 3 * PERIOD + 30 {
            -before.min((dose + PUSH as i64 - 1) / PUSH as i64)
        } else {
            0
        };
        let row = sim.step(due);
        let f = sim.w.measured.as_mut().unwrap();
        if dose == 0 {
            samples.append(&mut f.quotes);
        } else {
            f.quotes.clear();
        }
        if in_waves && (offset + 1 == PUSH || offset + 1 == PERIOD) {
            phase_flow.push([f.profitable_longs, f.closed_longs, f.entrants.len() as i64]);
        }
        flows.push([
            sim.w.history.last().unwrap().loss[0],
            sim.w.history.last().unwrap().close[0],
        ]);
        bars.push(row);
    }
    let quotes = std::array::from_fn::<_, 3, _>(|j| {
        if samples.is_empty() {
            return 0;
        }
        let k = samples.len() / 2;
        samples.select_nth_unstable_by_key(k, |a| a[j]).1[j]
    });
    sim.w.audit();
    assert_eq!(bars.iter().map(|b| b[9]).sum::<i64>(), sim.w.a[0].pos);
    json!({"dose":dose,"bars":bars,"retail_closes":flows,"phase_flow":phase_flow,"quote_medians":quotes,"quote_samples":samples.len(),"residual":sim.w.a[0].pos})
}

fn strategies(base: &Simulation) -> Vec<Value> {
    let mut rng = ChaCha8Rng::seed_from_u64(base.config.seed ^ 0xc014_52a1);
    let coins: Vec<i64> = (0..480)
        .map(|_| if rng.gen::<bool>() { 1 } else { -1 })
        .collect();
    strategies::RULES
        .iter()
        .map(|&rule| evaluate_rule(base, rule, &coins))
        .collect()
}

fn evaluate_rule(base: &Simulation, rule: strategies::Rule, coins: &[i64]) -> Value {
    use strategies::{Instruction, Rule};
    let mut sim = base.fork();
    sim.w.measured = None;
    let id = sim.w.a.len();
    sim.w.a.push(Account::default());
    let mut state = strategies::State::new(sim.w.book.last);
    let (mut peak, mut drawdown, mut max_lots, mut margin) = (0, 0, 0, false);
    for (t, &coin) in coins.iter().enumerate() {
        margin |= sim.w.a[id].pos.abs() > strategies::cap(&sim.w)
            || 80000 + strategies::net2(&sim.w) <= 0;
        let action = if margin || t >= 475 {
            Instruction::Clear
        } else {
            state.decide(&sim.w, rule, t, sim.model.unit as i64, coin)
        };
        if rule == Rule::ShortGrid && matches!(action, Instruction::Grid(..)) {
            sim.w.grid_expiry = sim.w.clock + 1 + LIFE;
        }
        sim.step_with(0, Some(action));
        if matches!(action, Instruction::Grid(..)) {
            strategies::cancel_grid(&mut sim.w);
        }
        let net = strategies::net2(&sim.w);
        peak = peak.max(net);
        drawdown = drawdown.max(peak - net);
        max_lots = max_lots.max(sim.w.a[id].pos.abs());
    }
    sim.w.audit();
    assert!(max_lots <= 15);
    json!({"rule":rule,"net":strategies::net2(&sim.w) as f64/2.,"volume":sim.w.trader_volume,
        "passive":sim.w.trader_passive,"dd":drawdown as f64/2.,"residual":sim.w.a[id].pos,
        "max_lots":max_lots,"margin":margin})
}

pub(super) fn suite(base: &Simulation, doses: [i64; 2]) -> Value {
    let cases = [0, doses[0], doses[1]].map(|q| market(base, q));
    json!({"job":base.config,"cases":cases,"rules":strategies(base)})
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn observes_both_sides_of_profitable_exits_and_distinct_active_entrants() {
        let mut w = World::new(19);
        w.bar = Bar::new(START);
        w.submit(1, -4, START, true, Reason::Normal);
        w.submit(2, 4, START, false, Reason::Normal);
        w.measured = Some(AcceptanceFlow::default());
        // The whale buys from an already profitable resting long.
        w.submit(2, -2, START + 3, true, Reason::Normal);
        w.submit(0, 2, i64::MAX, false, Reason::Normal);
        // A retail account actively closes its other two profitable lots.
        w.submit(3, 2, START + 1, true, Reason::Normal);
        w.submit(2, -2, 1, false, Reason::Normal);
        // Repeated opening buys by the same trader count once.
        w.submit(4, -3, START + 1, true, Reason::Normal);
        w.submit(5, 1, i64::MAX, false, Reason::Normal);
        w.submit(5, 2, i64::MAX, false, Reason::Normal);
        let f = w.measured.as_ref().unwrap();
        assert_eq!(
            (f.profitable_longs, f.closed_longs, f.entrants.len()),
            (4, 4, 1)
        );
        assert!(f.entrants.contains(&5));
        w.audit();
    }
}
