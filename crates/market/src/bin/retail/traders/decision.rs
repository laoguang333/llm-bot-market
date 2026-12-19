//! One ordinary trader's decision and order expiry. The caller owns the clock.
use super::*;

impl Simulation<'_> {
    // Only the early single-clock experiments consume the per-order
    // diagnostics. The four-clock simulation has its own per-minute report
    // and audits. Both paths keep the same orders, expiry queue, and RNG.
    pub(in crate::retail) fn decide<const DIAGNOSTICS: bool>(&mut self, now: usize) {
        self.decide_with::<DIAGNOSTICS>(now, |_, _, _| None, |_| None);
    }

    // Take over an existing opportunity only after the usual cancellation
    // and settlement. None = ordinary policy, Some = replacement, with the
    // flag indicating whether it left an order on the shared expiry queue.
    pub(in crate::retail) fn decide_with<const DIAGNOSTICS: bool>(
        &mut self,
        now: usize,
        replace: impl FnOnce(&mut World, usize, [u32; 6]) -> Option<bool>,
        reference: impl FnOnce(usize) -> Option<(i64, u32)>,
    ) {
        let w = &mut self.w;
        let m = self.model;
        w.clock += 1;
        let r: [u32; 6] = w.rng.gen();
        let u = |i: usize| (r[i] >> 8) as f32 / 16777216.;
        let n = self.config.population;
        let i = 1 + r[0] as usize % if r[1].is_multiple_of(2) { n / 10 } else { n };
        let a = &mut w.a[i];
        if a.order != 0 {
            let canceled = w.book.cancel(std::mem::take(&mut a.order));
            if DIAGNOSTICS {
                self.stats.replaced += canceled;
            }
        }
        let last = w.book.last;
        let pos = a.pos;
        if let Some(state) = &mut self.flow {
            state.settle(i, pos);
        }
        if let Some(resting) = replace(w, i, r) {
            if resting {
                self.queue
                    .push_back((now + self.config.life_seconds * 1000, w.seq));
            }
            return;
        }
        let a = &mut w.a[i];
        let cap = ((40000 + last * pos - a.ledger) / (last / 10).max(1)).clamp(0, 36);
        if pos.abs() > cap {
            // Diagnostic branch only. Over-limit shorts remain barred from taking risk.
            if pos < 0
                && matches!(self.config.acceptance, Some(PulseStudy::CoverDelay { .. }))
                && acceptance::fifth_pause(self.elapsed)
            {
                return;
            }
            let liquidation = match self.config.acceptance {
                Some(PulseStudy::Resilience { resilience }) if resilience.trim => {
                    resilience::margin_order(pos, cap)
                }
                _ => -pos,
            };
            if DIAGNOSTICS {
                self.stats.forced += liquidation.abs();
            }
            w.submit(
                i,
                liquidation,
                if pos < 0 { i64::MAX } else { 1 },
                false,
                Reason::Margin,
            );
            return;
        }
        let g = if self.config.mixed { (i - 1) % 5 } else { 0 };
        let s = PERIODS[g] as f32;
        if let Some(PulseStudy::Resilience { resilience }) = self.config.acceptance {
            if resilience.harvest(i, a, &w.history, m.unit) {
                let lots = ((pos.abs() + 2) / 3).min(3);
                w.submit(
                    i,
                    -pos.signum() * lots,
                    if pos > 0 { 1 } else { i64::MAX },
                    false,
                    Reason::Profit,
                );
                return;
            }
        }
        if let Some(PulseStudy::Distribution {
            distribution: settings,
        }) = self.config.acceptance
        {
            let gains_active = settings.bank_gains
                && (!settings.gains_from_third || self.elapsed >= WARM + distribution::THIRD_START);
            let reduction = if gains_active && distribution::take_gain(i, a, last, s, m.unit) {
                Some((3, Reason::Profit))
            } else if settings.responsive
                && distribution::reduce_loss(i, a, last, &w.history, s, m.unit)
            {
                Some((4, Reason::Guard))
            } else {
                None
            };
            if let Some((max_lots, reason)) = reduction {
                let lots = ((pos.abs() + 2) / 3).min(max_lots);
                w.submit(
                    i,
                    -pos.signum() * lots,
                    if pos > 0 { 1 } else { i64::MAX },
                    false,
                    reason,
                );
                return;
            }
        }
        let head = (i - 1) % N;
        let f = self.signals.forecast[g];
        let diverse = matches!(
            self.config.allocation,
            Allocation::Diverse | Allocation::Amplified
        );
        let mut x = [0.; 10];
        let phase = quotes::phase(i, self.config.line_phases);
        let (prob, opinion) = if let Some(network) = &m.lines {
            let mut prob = network.action(&self.signals.lines[phase], i);
            if self.config.neutral_line_direction {
                let each = 0.5 * (prob[0] + prob[2]);
                prob = [each, prob[1], each];
            }
            (prob, [0.; 2])
        } else {
            let opinion = if diverse {
                self.signals.opinions[g][panel::member(i)]
            } else {
                [f[m.horizon[head]], f[3]]
            };
            x = a.private(last, w.history.len(), m.unit * s.sqrt(), s);
            x[7] = (self.config.gain * opinion[0]).clamp(-1., 1.);
            x[8] = x[1] * opinion[1].clamp(0.1, 2.);
            (m.policy(head, x), opinion)
        };
        if DIAGNOSTICS {
            if self.config.capture && self.elapsed >= WARM && self.samples.len() < 32768 {
                self.samples.push(Example { head, x, prob });
            }
            self.stats.decisions += 1;
        }
        let draw = |p: [f32; 3]| {
            if u(2) < p[0] {
                -1i64
            } else if u(2) < p[0] + p[1] {
                0
            } else {
                1
            }
        };
        let sampled = draw(prob);
        if let Some(state) = &mut self.flow {
            if let Some(lots) = state.response(i, a, &w.history, m, prob, u(2), sampled) {
                if lots != 0 {
                    let reason = if a.pnl(w.history.last().unwrap().c) > 0. {
                        Reason::Profit
                    } else {
                        Reason::Guard
                    };
                    w.submit(i, lots, if lots > 0 { i64::MAX } else { 1 }, false, reason);
                }
                return;
            }
        }
        let execution = self.config.execution.account(i);
        let goal_gap = |score| intent::target(i, cap, score) - pos;
        if DIAGNOSTICS && diverse && !self.config.benchmark && self.elapsed >= WARM {
            // Shadow computation only. Same state, same uniform draw, no extra order.
            let mut common = x;
            common[7] = (self.config.gain * f[0]).clamp(-1., 1.);
            common[8] = x[1] * f[3].clamp(0.1, 2.);
            let other = m.policy(head, common);
            let changed = if execution.has_target() {
                let action = |choice, score| {
                    if choice == 0 {
                        0
                    } else {
                        goal_gap(score).signum()
                    }
                };
                action(draw(other), f[0]) != action(sampled, opinion[0])
            } else {
                draw(other) != sampled
            };
            self.stats.changed_actions += usize::from(changed);
            self.stats.probability_delta +=
                f64::from(((prob[2] - prob[0]) - (other[2] - other[0])).abs());
        }
        if sampled == 0 {
            return;
        }
        let gap = if execution.has_target() {
            let gap = goal_gap(opinion[0]);
            if DIAGNOSTICS {
                self.stats.target_active += 1;
                self.stats.target_satisfied += i64::from(gap == 0);
            }
            gap
        } else {
            sampled * (cap - sampled * pos)
        };
        let sign = gap.signum();
        if sign == 0 {
            return;
        }
        // Use conditional conviction (given a trade), with idiosyncratic
        // sizing and reservation-price noise. These are execution rules,
        // not an estimate of real traders' unobserved orders.
        let conviction = prob[if sign > 0 { 2 } else { 0 }] / (prob[0] + prob[2]).max(1e-8);
        let clip = 1 + (u(3) * 4. + conviction) as i64;
        let qty = if execution == intent::Mode::LineBudget {
            lines::available_clip(clip, sign, pos)
        } else {
            clip
        }
        .min(gap.abs());
        let qty = if let Some(state) = &mut self.flow {
            state.limit(i, self.elapsed, pos, sign, qty)
        } else {
            qty
        };
        if qty <= 0 {
            return;
        }
        // The quote uses the strategy's price reference and never peeks at the opposite book.
        let (market_pct, distance) = if let Some(style) = self.config.line_quotes {
            let mut chance = self.signals.lines[phase].quote_chance(i);
            if let Some(PulseStudy::Resilience { resilience }) = self.config.acceptance {
                if resilience.responsive_pct > 0 {
                    chance = resilience.urgency(
                        i,
                        sign,
                        self.signals.gaps[(i - 1) % lines::GROUPS],
                        chance,
                    );
                }
            }
            if let Some(fast) = style.liquidity(i, r[1], &self.signals.quote_states, chance) {
                quotes::liquidity_terms(
                    style,
                    fast,
                    self.config.market_pct,
                    m.unit,
                    u(5),
                    u(4) * 100.,
                )
            } else {
                style.terms(i, r[1], self.config.market_pct, m.unit, conviction, u(5))
            }
        } else {
            (
                self.config.market_pct as f32,
                (u(5) * m.unit * (1. - 0.5 * conviction)) as i64,
            )
        };
        let market = u(4) * 100. < market_pct;
        let limit = if execution.has_price() {
            let fair = self.prices[i].fair(i, PERIODS[g], &w.history, opinion[0], m.unit);
            let offset = if market {
                0.5 * m.unit
            } else {
                -u(5) * m.unit * (1. - 0.5 * conviction)
            };
            (fair + sign * offset.round() as i64).max(1)
        } else if market {
            if sign > 0 {
                i64::MAX
            } else {
                1
            }
        } else {
            let live = self.config.quote_at_live_trade
                || matches!(self.config.acceptance, Some(PulseStudy::Resilience { resilience }) if resilience.live(i));
            let anchor = if let Some((close, pct)) = reference(i) {
                // Offline quote timing study. Keep the same stable live
                // bucket as the ordinary rule and replace only its inputs.
                if resilience::live_bucket(i, pct) {
                    last
                } else {
                    close
                }
            } else if m.lines.is_some() && !live {
                self.signals.lines[phase].last_close()
            } else {
                last
            };
            let distance = match self.config.acceptance {
                Some(PulseStudy::Resilience { resilience }) if resilience.value_pct > 0 => {
                    resilience.distance(
                        i,
                        sign,
                        self.signals.gaps[(i - 1) % lines::GROUPS],
                        m.unit,
                        distance,
                    )
                }
                _ => distance,
            };
            (anchor - sign * distance).max(1)
        };
        if DIAGNOSTICS && self.config.line_quotes.is_some() && !market && w.measured.is_some() {
            let offset = sign * (limit - self.signals.lines[phase].last_close());
            self.stats.quote_through += i64::from(offset > 0) * qty;
            let ticks = offset.abs();
            self.stats.quote_distances[match ticks {
                0 => 0,
                1..=2 => 1,
                3..=5 => 2,
                6..=11 => 3,
                _ => 4,
            }] += qty;
        }
        if DIAGNOSTICS && diverse && (WARM + 10..WARM + 60).contains(&self.elapsed) {
            self.stats.goal_flow[usize::from(self.elapsed >= WARM + 20)][panel::member(i) / 20] +=
                sign * qty;
        }
        let volume = w.bar.v;
        w.submit(i, sign * qty, limit, !market, Reason::Normal);
        let filled = w.bar.v - volume;
        if DIAGNOSTICS {
            if execution.has_target() {
                if opinion[0] > 0. && sign < 0 && pos > 0 {
                    self.stats.bull_long_sold += filled.min(pos);
                } else if opinion[0] < 0. && sign > 0 && pos < 0 {
                    self.stats.bear_short_bought += filled.min(-pos);
                }
            }
            if market {
                self.stats.market += qty;
                self.stats.market_filled += filled;
            } else {
                self.stats.limit += qty;
                self.stats.limit_crossed += filled;
                self.stats.posted += qty - filled;
            }
        }
        if !market && filled < qty {
            self.queue
                .push_back((now + self.config.life_seconds * 1000, w.seq));
        }
    }

    pub(in crate::retail) fn expire<const DIAGNOSTICS: bool>(&mut self, now: usize) {
        while self.queue.front().is_some_and(|&(at, _)| at <= now) {
            let (_, id) = self.queue.pop_front().unwrap();
            let canceled = self.w.book.cancel(id);
            if DIAGNOSTICS {
                self.stats.expired += canceled;
            }
        }
    }
}
