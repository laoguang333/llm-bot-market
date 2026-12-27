use super::*;

// Stock targets are in units of the account's neutral holding. Position limits,
// buying power, lot size and the actual remaining GTC are applied by Learner.
impl Profile {
    pub(in crate::dividend_lab) fn proposal(
        &mut self,
        o: &Observation,
        assets: &[Belief],
        s: usize,
        plan: Option<Intent>,
    ) -> Proposal {
        if matches!(self.style, Control | Memory) {
            return Proposal::Original;
        }
        let book = &o.books[s];
        let q = o.account.shares[s];
        let base = assets[s].target(
            o.account.equity,
            book.mark,
            assets.len(),
            self.capital && self.style != Spread,
        );
        // Relative mandates invest part of newly subscribed principal and
        // scale back on redemption. Value-based desks already scale with
        // equity. Makers use available cash and real inventory bands instead.
        let base = if self.stats.trading_only
            && !self.capital
            && self.style != Spread
            && self.net_withdrawn != 0
        {
            let adjustment =
                -(self.net_withdrawn as f64) / (2. * assets.len() as f64 * book.mark as f64);
            base + adjustment.clamp(-0.35 * base, 0.50 * base)
        } else {
            base
        };
        let position = q as f64 / base;
        let entry = f64::from(self.stats.entry_bps);
        let exit = f64::from(self.stats.exit_bps);
        if self.defensive && self.style == Shield {
            // A defensive account prioritizes reducing absolute exposure.
            let keep = if self.protect_income {
                // Protect income on stronger holdings instead of liquidating
                // the entire basket at the same percentage on a market drop.
                0.75 + 0.25 * (self.state[s].income / entry / 2.).clamp(-1., 1.)
            } else {
                0.55
            };
            let trim = q - (keep * base).floor() as Qty;
            if trim <= 0 {
                return Proposal::Wait;
            }
            let floor = (book.last.max(1) * 995 / 1000).max(1);
            return Proposal::Limit(
                Side::Sell,
                book.best_bid().unwrap_or(book.last).max(floor),
                trim,
            );
        }
        if self.style == Spread {
            let neutral = self.neutral_inventory(assets[s].initial);
            if self.bilateral() {
                return self.maker(o, s, neutral, self.reserve_spread(o, assets));
            }
            if self.guard_quotes {
                if neutral < assets[s].initial {
                    if let Some(order) = self.trim_core(o, s, neutral) {
                        return order;
                    }
                }
                return self.guarded_post(o, s, entry);
            }
            if self.defensive && (position - 1.).abs() < 0.01 {
                return Proposal::Wait;
            }
            return self.post(o, s, position, entry, exit, plan);
        }

        let x = self.state[s];
        // Estimate two ticket fees and a one-tick move before opening a
        // deviation. Reversals, actual profit sales and risk exits stay live.
        let entry = if self.revised {
            let p = book.mark.max(1);
            let threshold = if self.style == Flow {
                // A brief imbalance needs room for an immediate reversal.
                // Account for a visible spread on both legs of a fast trade.
                let spread = book
                    .best_ask()
                    .zip(book.best_bid())
                    .map_or(1, |(ask, bid)| (ask - bid).max(1));
                2 * (self.fee_at(p) + spread)
            } else {
                2 * self.fee_at(p) + 1
            };
            entry.max(threshold as f64 * 10_000. / p as f64)
        } else {
            entry
        };
        let score = if self.revised && self.style != Shield {
            self.live_score(s, entry)
        } else {
            match self.style {
                // Carry favours persistent individual income. Rotation ranks this
                // account's ten opportunities, with no information about peers.
                Carry => x.income + 0.18 * x.gap(),
                Rotation => {
                    let quality = |a: Signal| a.income + 0.55 * a.trend();
                    let better = self
                        .state
                        .iter()
                        .filter(|&&v| quality(v) > quality(x))
                        .count();
                    let worse = self
                        .state
                        .iter()
                        .filter(|&&v| quality(v) < quality(x))
                        .count();
                    let rank = (worse as f64 - better as f64) / self.state.len() as f64;
                    220. * rank + 0.3 * quality(x)
                }
                // A price discount is not self-confirming on a persistent
                // decline. Limit the gap contribution and look at the live tape.
                Discount if self.confirm_value => {
                    x.income + 0.42 * x.gap().clamp(-150., 150.) + 0.22 * x.trend() + 30. * x.flow
                }
                Discount => x.gap() + 0.80 * x.income,
                Shield => 0.65 * x.income + 0.75 * x.trend().min(0.) - 0.3 * x.gap().abs(),
                Trend if self.stats.short_trend == Some(true) => {
                    0.65 * x.trend() + 0.35 * 10_000. * (x.spot / x.fast - 1.) + 42. * x.flow
                }
                Trend => x.trend(),
                Fade if self.confirm_value => 0.72 * x.gap() + 0.65 * x.trend() + 55. * x.flow,
                Fade => x.gap() + 0.2 * x.trend(),
                Flow => x.flow * 110. + 0.12 * x.trend(),
                _ => unreachable!(),
            }
        };
        let state = &mut self.state[s];
        if self.style == Trend && state.stopped && score > exit {
            state.bias = 0;
        } else {
            state.stopped = false;
            state.latch(score, entry, exit);
        }
        if self.style == Trend
            && state.bias > 0
            && state.spot * (1. + 2. * entry / 10_000.) < state.high
        {
            state.bias = 0;
            state.stopped = true;
        }
        let mut direction = f64::from(state.bias);
        if self.stats.short_trend == Some(true) {
            if state.bias != x.bias {
                state.biased_since = o.tick;
            }
            let elapsed = o.tick.saturating_sub(state.biased_since);
            let horizon = (self.span * 2 / 3).clamp(35, 110);
            // A fading signal cannot renew its own clock. Close the
            // deviation through actual orders over the remaining decisions.
            let life = 1.
                - f64::from(elapsed.saturating_sub(horizon / 2)) / f64::from(horizon - horizon / 2);
            let room = self.window_left as f64 / assets.len() as f64;
            direction *= life.min((room - 1.) / 2.).clamp(0., 1.);
        }
        let size = (score.abs() / entry).clamp(1., 4.);
        let target = match self.style {
            Carry => 1. + direction * (0.25 + 0.32 * size),
            Rotation => 1. + direction * (0.40 + 0.23 * size),
            Discount if self.revised => {
                // Up to 60% of a normal position follows persistent income,
                // and a separate slice buys discounts or sells premiums.
                // A rally cannot make the whole income book flip at once.
                let income = (self.carry_edge(s) / (3. * entry)).clamp(-1., 1.);
                1. + 0.60 * income + direction * 0.16 * size
            }
            Discount => 1. + direction * 0.28 * size,
            Shield => 0.95 + direction * 0.48,
            Trend => 1. + direction * (0.18 + 0.11 * size),
            Fade if self.revised => 1. + direction * 0.13 * size,
            Fade => 1. + direction * 0.20 * size,
            Flow if self.revised => 1. + direction * 0.12,
            Flow => 1. + direction * 0.20,
            _ => unreachable!(),
        }
        .max(0.);
        // Relative mandates limit active bets on a drawdown. Underweights
        // can be bought back. A synchronized stop on the entire float would
        // leave no natural buyer even when private income is unchanged.
        let target = if self.defensive {
            let factor = match self.style {
                Carry => 0.6,
                Rotation => 0.35,
                Discount => 0.45,
                Fade | Flow | Trend => 0.,
                _ => unreachable!(),
            };
            1. + factor * (target - 1.)
        } else {
            target
        };
        let mut target = (base * target).round() as Qty;
        #[cfg(feature = "dividend-motive-audit")]
        let before_cap = target;
        if self.revised && !self.stats.trading_only && target > q && target as f64 > base {
            // Reserve capacity for independent moves in other stocks. This
            // only limits new risk. Appreciation never forces a core sale.
            let available = o.account.equity.max(0);
            let room = (available - available / 4 - o.account.gross).max(0);
            let single = if self.style == Carry && self.carry_edge(s) >= 2. * entry {
                available / 4
            } else {
                available / 5
            };
            let price = book.best_ask().unwrap_or(book.mark).max(1);
            let ceiling = (single / price).min(q + room / price);
            target = target.min(ceiling.max(q).max(base.round() as Qty));
        }
        #[cfg(feature = "dividend-motive-audit")]
        self.record_motive(o, s, x, base, score, entry, before_cap, target);
        if !self.longs.is_empty() {
            if let Some(exit) = self.take_profit(o, s, target) {
                return exit;
            }
        }
        let diff = target - q;
        let tolerance = if self.revised && !self.defensive {
            ((base * 0.04).floor() as Qty).min(self.lot / 2)
        } else {
            0
        };
        if diff.abs() <= tolerance {
            return Proposal::Wait;
        }

        // A stale valuation constrains willingness to pay, even when a new
        // quote has appeared. The live touch may improve the requested price.
        let direction = diff.signum() as f64;
        let urgency = match self.style {
            Carry | Rotation | Shield => 0.40,
            Discount | Fade => 0.20,
            Trend | Flow => 0.60,
            _ => unreachable!(),
        };
        let edge = if self.state[s].bias == 0 {
            exit
        } else {
            urgency * score.abs()
        };
        let adding = (q as f64 - base) * direction >= 0.;
        let anchor = match self.style {
            // Trade an emerging imbalance. If the price has already run
            // ahead of the mark, do not add the same forecast twice.
            Flow if self.revised && adding && !self.defensive => {
                let mark = book.mark as f64;
                if direction > 0. {
                    x.spot.min(mark)
                } else {
                    x.spot.max(mark)
                }
            }
            Discount => x.spot + 0.20 * (x.slow - x.spot),
            Fade => x.spot + 0.14 * (x.slow - x.spot),
            Carry => x.spot + 0.10 * (x.slow - x.spot),
            _ => x.spot,
        };
        // Revalue the last mark when the desk first returns after a pause.
        // The order is still constrained by its own inventory and cash.
        let reservation = anchor * (1. + (self.revision(s) + direction * edge.min(175.)) / 10_000.);
        // Staged execution needs to know the surplus at the visible touch.
        // All other paths keep the historical one-level crossing limit.
        let stage = self.adaptive.is_some_and(|opts| opts.patient) && !self.defensive;
        let passive = if self.revised && adding && !self.defensive {
            self.passive_bound(book, x, score, direction)
        } else {
            None
        };
        if diff > 0 {
            let mut p = (reservation.floor() as Price).clamp(1, 100_000_000);
            if let Some(bound) = passive {
                p = p.min(bound);
                if p < 1 {
                    return Proposal::Wait;
                }
            }
            Proposal::Limit(
                Side::Buy,
                if stage {
                    p
                } else {
                    p.min(book.best_ask().unwrap_or(p))
                },
                diff,
            )
        } else {
            let mut p = (reservation.ceil() as Price).clamp(1, 100_000_000);
            if let Some(bound) = passive {
                p = p.max(bound);
                if p > 100_000_000 {
                    return Proposal::Wait;
                }
            }
            Proposal::Limit(
                Side::Sell,
                if stage {
                    p
                } else {
                    p.max(book.best_bid().unwrap_or(p))
                },
                -diff,
            )
        }
    }

    /// Provide one side at a time. Skew the next quote back towards neutral
    /// inventory and require room for a fee on either side of the round trip.
    fn post(
        &self,
        o: &Observation,
        s: usize,
        position: f64,
        entry: f64,
        exit: f64,
        plan: Option<Intent>,
    ) -> Proposal {
        let b = &o.books[s];
        let x = self.state[s];
        let side = if position > 1. {
            Side::Sell
        } else if position < 1. {
            Side::Buy
        } else if x.trend().abs() >= entry {
            // A persistent tape can sweep stale quotes. When flat, avoid
            // providing the side facing the sustained order flow.
            if x.trend() > 0. {
                Side::Buy
            } else {
                Side::Sell
            }
        } else if let Some(i) = plan {
            i.side
        } else if let Some(order) = o.open_orders.iter().find(|ord| ord.stock == s) {
            order.side
        } else if (x.spot - x.slow) * 10_000. / x.slow > exit
            || (x.spot == x.slow && self.prefer_ask)
        {
            Side::Sell
        } else {
            Side::Buy
        };
        let mid = (0.60 * x.spot + 0.40 * x.fast) * (1. - 0.004 * (position - 1.));
        let fee = self
            .minimum
            .max((mid.ceil() as i64 * self.fee + 9999) / 10_000);
        let half = (mid * entry / 20_000.).max(fee as f64 + 0.5)
            + if position == 1. {
                (x.fast - x.slow).abs() * 0.25
            } else {
                0.
            };
        let mut limit = match side {
            Side::Buy => (mid - half)
                .min(x.spot - fee as f64 - 0.5)
                .floor()
                .min((b.best_ask().unwrap_or(100_000_001) - 1) as f64),
            Side::Sell => (mid + half)
                .max(x.spot + fee as f64 + 0.5)
                .ceil()
                .max((b.best_bid().unwrap_or(0) + 1) as f64),
        } as Price;
        let lot = self.working[s];
        let amount = if lot.qty == 0 {
            Qty::MAX
        } else {
            lot.qty.abs()
        };
        if lot.qty != 0 && !self.defensive && o.tick.saturating_sub(lot.since) < 3 * self.span {
            // Leave room for the closing fee plus a small profit. Once the
            // holding period expires, work the current book even at a loss.
            let cost = -(lot.cash as f64) / lot.qty as f64;
            let margin = fee as f64 + (exit * x.spot / 10_000.).max(1.);
            limit = match side {
                Side::Buy => limit.min((cost - margin).floor() as Price),
                Side::Sell => limit.max((cost + margin).ceil() as Price),
            };
        }
        if !(1..=100_000_000).contains(&limit) {
            return Proposal::Wait;
        }
        Proposal::Limit(side, limit, amount)
    }
}
