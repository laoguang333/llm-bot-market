//! Each research condition starts with the same warmed accounts and FIFO queues.
use super::*;
use serde_json::{json, Value};

impl<'a> Simulation<'a> {
    pub(super) fn fork(&self) -> Self {
        let mut w = self.w.branch();
        w.audit();
        w.measured = Some(AcceptanceFlow::default());
        Self {
            w,
            model: self.model,
            activity: self.activity,
            config: self.config,
            prices: self.prices.clone(),
            flow: self.flow.clone(),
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

pub(super) fn fifth_pause(elapsed: usize) -> bool {
    let start = WARM + START_AT + 4 * PERIOD + PUSH;
    (start..start + PERIOD - PUSH).contains(&elapsed)
}

fn cohort_snapshot(w: &World, t: usize) -> Value {
    let e = w.measured.as_ref().unwrap().episode.as_ref().unwrap();
    let mut accounts = 0;
    let mut capacity_lots = 0;
    let mut equity = 0;
    for (i, a) in w.a.iter().enumerate().skip(1) {
        if e.never_long[i] && a.pos == 0 {
            accounts += 1;
            let funds = 40000 - a.ledger;
            capacity_lots += (funds / (w.book.last / 10).max(1)).clamp(0, 36);
            equity += funds;
        }
    }
    let waiting: i64 = w
        .book
        .resting_orders()
        .filter(|o| {
            let i = o.account as usize;
            i > 0 && e.never_long[i] && w.a[i].pos == 0 && o.side == Buy && o.price < w.book.last
        })
        .map(|o| o.qty)
        .sum();
    json!({"minute":t,"flat":accounts,"buy_capacity_lots":capacity_lots,"equity":equity,"lower_bids_lots":waiting})
}

fn market(base: &Simulation, dose: i64, rounds: usize, extended: bool) -> Value {
    let mut sim = base.fork();
    let diagnostic = matches!(base.config.acceptance, Some(PulseStudy::Resilience { .. }));
    let mut exits = vec![];
    let mut mid = vec![];
    let mut no_response = vec![];
    let mut no_loss = vec![];
    let mut fixed_risk = vec![];
    let mut no_entries = vec![];
    let mut split = None;
    let mut desk = vec![];
    let mut trimmed = vec![];
    if let Some(state) = &mut sim.flow {
        state.clipped = 0;
        state.paused = 0;
        sim.w.measured.as_mut().unwrap().makers = Some(MakerFills {
            retail: sim.config.population,
            ..Default::default()
        });
    }
    if diagnostic {
        // Count only filled profit orders. No sales are deferred.
        sim.w.measured.as_mut().unwrap().release = Some(ReleaseFlow::default());
    }
    let mut bars = vec![];
    let mut flows = vec![];
    let mut order_start = 0;
    let mut samples = vec![];
    let mut phase_flow = vec![];
    let mut episode_rows = vec![];
    let mut cohort = vec![];
    for t in 0usize..480 {
        let cycle = t.saturating_sub(START_AT);
        let offset = cycle % PERIOD;
        let in_waves = (START_AT..START_AT + rounds * PERIOD).contains(&t);
        // Fork once at this path's final stop, before any more orders.
        if diagnostic && rounds > 0 && t == START_AT + (rounds - 1) * PERIOD + PUSH {
            if let Some(PulseStudy::Resilience { resilience }) = sim.config.acceptance {
                if let Some(plan) = resilience.flow {
                    if plan.split_check {
                        split = Some(flow::split_probe(&sim));
                    }
                    // Remove only new flat-maker entries for five minutes. Existing
                    // orders expire normally, all inventory can still be unwound.
                    // For the final 15 minutes the exact same policy runs in both.
                    if plan.probe_entries() {
                        let mut control = sim.fork();
                        control.w.measured.as_mut().unwrap().makers = Some(MakerFills {
                            retail: control.config.population,
                            ..Default::default()
                        });
                        for minute in 0..(PERIOD - PUSH) {
                            control.flow.as_mut().unwrap().pause_entries = minute < 5;
                            let row = control.step(0);
                            let tape = control
                                .w
                                .measured
                                .as_mut()
                                .unwrap()
                                .makers
                                .as_mut()
                                .unwrap();
                            let [buy, sell] = std::mem::take(&mut tape.retail_loss);
                            no_entries.push([
                                row[3],
                                buy,
                                sell,
                                control.stats.last_mid_twice.unwrap_or(0),
                            ]);
                        }
                        control.w.audit();
                    }
                    if plan.has_response() {
                        let mut control = sim.fork();
                        control.flow.as_mut().unwrap().suppress = flow::Suppress::Both;
                        for _ in PUSH..PERIOD {
                            let row = control.step(0);
                            let b = control.w.history.last().unwrap();
                            no_loss.push([row[3], b.loss[0], b.loss[1], b.forced[0], b.forced[1]]);
                        }
                        control.w.audit();
                    }
                    if plan.makers_per_4000 > 0 && !plan.constant_risk {
                        let mut control = sim.fork();
                        control.flow.as_mut().unwrap().plan.constant_risk = true;
                        for _ in PUSH..PERIOD {
                            fixed_risk.push(control.step(0)[3]);
                        }
                        control.w.audit();
                    }
                }
                if resilience.compare_trim {
                    let mut control = sim.fork();
                    let mut settings = resilience;
                    settings.trim = true;
                    settings.compare_trim = false;
                    control.config.acceptance = Some(PulseStudy::Resilience {
                        resilience: settings,
                    });
                    for _ in PUSH..PERIOD {
                        let row = control.step(0);
                        let bar = control.w.history.last().unwrap();
                        trimmed.push([row[3], bar.forced[0], bar.forced[1]]);
                    }
                    control.w.audit();
                }
                if resilience.harvest_pct > 0 || resilience.uses_gap() {
                    let mut control = sim.fork();
                    let mut resilience = resilience;
                    resilience.harvest_pct = 0;
                    resilience.responsive_pct = 0;
                    resilience.value_pct = 0;
                    control.config.acceptance = Some(PulseStudy::Resilience { resilience });
                    for _ in PUSH..PERIOD {
                        no_response.push(control.step(0)[3]);
                    }
                    control.w.audit();
                }
            }
        }
        if extended && t == START_AT {
            sim.w.measured.as_mut().unwrap().episode = Some(PulseEpisode {
                never_long: sim.w.a.iter().map(|a| a.pos == 0).collect(),
                ..Default::default()
            });
        }
        if extended && !diagnostic && t >= START_AT && (offset == 0 || offset == PUSH) {
            cohort.push(cohort_snapshot(&sim.w, t));
        }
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
        } else if !extended && t >= START_AT + rounds * PERIOD + 30 {
            -before.min((dose + PUSH as i64 - 1) / PUSH as i64)
        } else {
            0
        };
        let profit_before = sim.w.measured.as_ref().unwrap().profitable_longs;
        let row = sim.step(due);
        let f = sim.w.measured.as_mut().unwrap();
        if diagnostic {
            let bar = sim.w.history.last().unwrap();
            if let Some(state) = &mut sim.flow {
                let [pb, ps, ab, ac, to_whale] =
                    std::mem::take(&mut f.makers.as_mut().unwrap().lots);
                let [buy, sell] = std::mem::take(&mut f.makers.as_mut().unwrap().retail_loss);
                let positions = &sim.w.a[sim.config.population + 1..];
                let net = positions.iter().map(|a| a.pos).sum::<i64>();
                let gross = positions.iter().map(|a| a.pos.abs()).sum::<i64>();
                let pnl = net * bar.c - positions.iter().map(|a| a.ledger).sum::<i64>();
                desk.push([
                    pb,
                    ps,
                    ab,
                    ac,
                    to_whale,
                    net,
                    gross,
                    pnl,
                    std::mem::take(&mut state.clipped),
                    std::mem::take(&mut state.paused),
                    bar.stop[0],
                    bar.stop[1],
                    bar.loss[0],
                    bar.loss[1],
                    buy,
                    sell,
                ]);
            }
            mid.push(sim.stats.last_mid_twice);
            let [buy, sell] = std::mem::take(&mut f.release.as_mut().unwrap().profit_orders);
            exits.push([
                bar.close[0],
                bar.close[1],
                bar.forced[0],
                bar.forced[1],
                buy,
                sell,
            ]);
        }
        if let Some(e) = &mut f.episode {
            let bar = sim.w.history.last().unwrap();
            episode_rows.push([
                std::mem::take(&mut e.first_active),
                std::mem::take(&mut e.first_passive),
                std::mem::take(&mut e.passive_short),
                std::mem::take(&mut e.whale_notional),
                std::mem::take(&mut e.ask_samples),
                std::mem::take(&mut e.ask_lots),
                bar.loss[0],
                bar.close[0],
                bar.forced[0],
                f.profitable_longs - profit_before,
            ]);
        }
        if dose == 0 && !extended {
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
    if diagnostic {
        let mut data = json!({"dose":dose,"rounds":rounds,"bars":bars,"episode":episode_rows,
            "exits":exits,"mid_close_twice":mid,"no_response":no_response,
            "trimmed":trimmed,"held":sim.w.a[0].pos});
        if sim.flow.is_some() {
            data["desk"] = json!(desk);
            data["no_loss"] = json!(no_loss);
            data["fixed_risk"] = json!(fixed_risk);
            data["no_entries"] = json!(no_entries);
            if let Some(probe) = split {
                data["split"] = json!(probe);
            }
        }
        data
    } else if extended {
        json!({"dose":dose,"rounds":rounds,"bars":bars,"episode":episode_rows,"cohort":cohort,"held":sim.w.a[0].pos})
    } else {
        json!({"dose":dose,"bars":bars,"retail_closes":flows,"phase_flow":phase_flow,"quote_medians":quotes,"quote_samples":samples.len(),"residual":sim.w.a[0].pos})
    }
}

fn strategies(base: &Simulation, rules: &[strategies::Rule]) -> Vec<Value> {
    let mut rng = ChaCha8Rng::seed_from_u64(base.config.seed ^ 0xc014_52a1);
    let coins: Vec<i64> = (0..480)
        .map(|_| if rng.gen::<bool>() { 1 } else { -1 })
        .collect();
    rules
        .iter()
        .map(|&rule| evaluate_rule(base, rule, &coins))
        .collect()
}

pub(super) fn evaluate_rule(base: &Simulation, rule: strategies::Rule, coins: &[i64]) -> Value {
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

pub(super) fn suite(base: &Simulation, plan: PulseStudy) -> Value {
    match plan {
        PulseStudy::Resilience { resilience } => {
            let mut cases = vec![market(base, 0, 0, true)];
            for (i, dose) in resilience.doses.into_iter().enumerate() {
                if i == 1 && dose == resilience.doses[0] {
                    break;
                }
                for rounds in 1..=5 {
                    cases.push(market(base, dose, rounds, true));
                }
            }
            use strategies::Rule::{Cross, Grid, Martingale};
            let rules = strategies(base, &[Cross, Grid, Martingale]);
            json!({"job":base.config,"cases":cases,"rules":rules})
        }
        PulseStudy::LineWaves { line_waves } => {
            let paths = [0, 1, 2, 3].map(|rounds| intent::path(base, line_waves, rounds));
            use strategies::Rule::{Cross, Grid, Martingale};
            let rules = strategies(base, &[Cross, Grid, Martingale]);
            json!({"job":base.config,"paths":paths,"rules":rules})
        }
        PulseStudy::Three(doses) => {
            let cases = [0, doses[0], doses[1]].map(|q| market(base, q, 3, false));
            json!({"job":base.config,"cases":cases,"rules":strategies(base,&strategies::RULES)})
        }
        PulseStudy::Extended { five_waves } => {
            let mut cases = vec![market(base, 0, 0, true)];
            for dose in five_waves {
                for rounds in 3..=5 {
                    cases.push(market(base, dose, rounds, true));
                }
            }
            json!({"job":base.config,"cases":cases})
        }
        PulseStudy::CoverDelay { delay_short_cover } => market(base, delay_short_cover, 5, true),
        PulseStudy::Distribution {
            distribution: settings,
        } => distribution::suite(base, settings),
        PulseStudy::BuyPace { buy_pace } => distribution::pace_study(base, buy_pace),
        PulseStudy::IntentStudy { intent_study } => intent::suite(
            base,
            intent_study,
            &[
                intent::Mode::Original,
                intent::Mode::Price,
                intent::Mode::Target,
                intent::Mode::Both,
            ],
        ),
        PulseStudy::IntentMixture { intent_mixture } => intent::suite(
            base,
            intent_mixture,
            &[
                intent::Mode::Original,
                intent::Mode::Target,
                intent::Mode::Mixed,
                intent::Mode::MixedTarget,
            ],
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn initial_flat_cohort_counts_only_the_first_long_on_either_side() {
        let mut e = PulseEpisode {
            never_long: vec![false, true, true, false],
            ..Default::default()
        };
        e.observe(1, true, -3, 3); // Just covered.
        e.observe(1, false, -2, 3); // Flipped long on a resting bid.
        e.observe(1, true, 0, 1); // Later round trip.
        e.observe(2, true, 0, 2);
        e.observe(3, true, 0, 1); // Already held a position at the start.
        e.observe(0, true, 0, 1000);
        assert_eq!((e.first_active, e.first_passive), (1, 1));
    }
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
