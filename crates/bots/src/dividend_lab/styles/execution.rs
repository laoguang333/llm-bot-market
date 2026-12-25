//! Execution uses the agent's own remaining time and observable liquidity.
use super::*;
use crate::dividend_lab::activity::Budget;

impl Profile {
    fn retreat(&self, s: usize, side: Side, now: Tick, mid: f64) -> Price {
        self.feedback
            .as_ref()
            .map_or(0, |f| f.retreat(s, side, now, mid))
    }
    pub(in crate::dividend_lab) fn bilateral(&self) -> bool {
        self.style == Spread && self.adaptive.is_some_and(|x| x.two_sided)
    }

    /// The normal decision can also pull stale sides in the other books.
    /// Leave a quote in place if it still pays for the next fee. Do not
    /// replace it or assume the cancellation succeeded before rechecking.
    pub(in crate::dividend_lab) fn withdraw(
        &self,
        o: &Observation,
        stock: usize,
        actions: &mut Vec<bot_api::Action>,
        max: usize,
    ) {
        if !self.guard_quotes || !self.bilateral() || self.switched {
            return;
        }
        for order in &o.open_orders {
            if actions.len() >= max {
                break;
            }
            let s = order.stock;
            if s == stock {
                continue;
            }
            let b = &o.books[s];
            let x = self.state[s];
            let touch = match (b.best_bid(), b.best_ask()) {
                (Some(bid), Some(ask)) => 0.5 * (bid + ask) as f64,
                _ => b.mark as f64,
            };
            let fair = touch * (1. + Self::tilt(x));
            let edge = if order.side == Side::Buy {
                fair - order.price as f64
            } else {
                order.price as f64 - fair
            };
            let fee = self.minimum.max((order.price * self.fee + 9999) / 10_000);
            if edge < fee as f64 {
                actions.push(bot_api::Action::Cancel {
                    order_id: order.order_id,
                });
            }
        }
    }

    /// Size an investor-funded market maker's entire neutral basket at
    /// current marks. With a 20% inventory band, 70% neutral leaves room
    /// to accept fills across five books and still pay the investor.
    pub(in crate::dividend_lab) fn size_inventory(
        &mut self,
        o: &Observation,
        assets: &[Belief],
        due: i64,
    ) {
        if !self.guard_quotes || self.last_update != Some(o.tick) {
            return;
        }
        let basket = assets
            .iter()
            .zip(&o.books)
            .map(|(a, b)| a.initial as f64 * b.mark as f64)
            .sum::<f64>();
        self.inventory_scale =
            (0.70 * (o.account.equity - due).max(0) as f64 / basket.max(1.)).min(1.);
    }

    pub(in crate::dividend_lab) fn neutral_inventory(&self, initial: Qty) -> Qty {
        if self.inventory_scale >= 1. {
            initial
        } else {
            ((initial as f64 * self.inventory_scale).floor() as Qty).max(1)
        }
    }

    /// The single-sided desk also sells excess core at a passive price.
    /// Only actual sold shares reduce the intended buyback. Keep the net
    /// cost of the remaining working lot; custody and P&L never move here.
    pub(super) fn trim_core(&mut self, o: &Observation, s: usize, target: Qty) -> Option<Proposal> {
        let lot = &mut self.working[s];
        let held = o.account.shares[s];
        if lot.qty < 0 {
            let need = (target - held).max(0).min(-lot.qty);
            lot.cash = lot.cash * i128::from(need) / i128::from(-lot.qty);
            lot.qty = -need;
        }
        if held <= target || lot.qty != 0 {
            return None;
        }
        let b = &o.books[s];
        let ask = b
            .best_ask()
            .unwrap_or(b.mark)
            .max(b.best_bid().unwrap_or(0) + 1);
        Some(if (1..=100_000_000).contains(&ask) {
            Proposal::Limit(Side::Sell, ask, (held - target).min(self.lot))
        } else {
            Proposal::Wait
        })
    }

    /// Fraction of the operator's initial cash cushion which is no longer
    /// covered by equity after marking its neutral share target. A new
    /// operator has its own entry equity and targets. No assumed fill.
    pub(super) fn reserve_spread(&self, o: &Observation, assets: &[Belief]) -> f64 {
        let Some(opening) = self.maker_opening else {
            return 0.;
        };
        let mut before = i128::from(opening);
        let mut now = i128::from(o.account.equity);
        for (asset, book) in assets.iter().zip(&o.books) {
            before -= i128::from(asset.initial) * i128::from(asset.opening);
            now -= i128::from(asset.initial) * i128::from(book.mark);
        }
        (1. - now as f64 / before.max(1) as f64).clamp(0., 1.) * 0.0025
    }

    fn tilt(x: Signal) -> f64 {
        (0.45 * x.trend() + 65. * x.flow).clamp(-70., 70.) / 10_000.
    }

    /// A maker has real inventory and never crosses the observed book. A new
    /// quote can still execute on arrival if the market moved in the meantime.
    pub(super) fn maker(&self, o: &Observation, s: usize, initial: Qty, reserve: f64) -> Proposal {
        let b = &o.books[s];
        let x = self.state[s];
        let band = (initial / if self.guard_quotes { 5 } else { 2 }).max(1);
        let inventory = (o.account.shares[s] - initial) as f64 / band as f64;
        // Keep half-cent midpoints. Integer truncation would systematically
        // move quotes down when the spread is one cent.
        let touch = match (b.best_bid(), b.best_ask()) {
            (Some(bid), Some(ask)) => 0.5 * (bid + ask) as f64,
            _ => b.mark as f64,
        };
        let center = if self.guard_quotes {
            // Anticipate the next sweep from public depth, recent aggressors
            // and the account's own moving averages. Never inspect identities.
            touch * (1. + Self::tilt(x))
        } else {
            0.55 * touch + 0.30 * b.mark as f64 + 0.15 * x.fast
        };
        let mid = center * (1. - 0.004 * inventory.clamp(-1., 1.));
        let fee = self
            .minimum
            .max((self.fee * mid.ceil() as i64 + 9999) / 10_000);
        let deviation = (touch - x.fast).abs().min(center * 0.04);
        let space = if self.guard_quotes {
            1.5 * fee as f64 + 0.5
        } else {
            fee as f64 + 0.5
        };
        let half = (mid * f64::from(self.stats.entry_bps) / 30_000.).max(space)
            + if self.guard_quotes { 0.32 } else { 0.18 } * deviation;
        let mut bid = ((mid - half).floor() as Price).min(b.best_ask().unwrap_or(100_000_001) - 1);
        let mut ask = ((mid + half).ceil() as Price).max(b.best_bid().unwrap_or(0) + 1);
        // Do not obstruct the side that brings an existing position back.
        // A learned concession and the capital limit can cover the
        // same adverse fills. Impose the larger one only once.
        let surcharge = if reserve > 0. {
            (mid * reserve).round() as Price
        } else {
            0
        };
        if inventory >= 0. {
            bid -= self.retreat(s, Side::Buy, o.tick, mid).max(surcharge);
        }
        if inventory <= 0. {
            ask += self.retreat(s, Side::Sell, o.tick, mid).max(surcharge);
        }
        Proposal::Both {
            bid,
            ask,
            band: if self.defensive { 0 } else { band },
        }
    }

    /// Work a single lot. Entry is passive, a closing order may cross
    /// only after the observed move runs against the position.
    pub(super) fn guarded_post(&self, o: &Observation, s: usize, entry: f64) -> Proposal {
        let b = &o.books[s];
        let lot = self.working[s];
        let x = self.state[s];
        let pressure = 0.45 * x.trend() + 65. * x.flow;
        let (Some(bid), Some(ask)) = (b.best_bid(), b.best_ask()) else {
            return Proposal::Wait;
        };
        let mid = (bid + ask) as f64 * 0.5;
        let fee = self.minimum.max((ask * self.fee + 9999) / 10_000);
        if lot.qty == 0 {
            if self.defensive || (pressure.abs() < entry * 0.5 && ask - bid <= 2 * fee) {
                return Proposal::Wait;
            }
            let half = (mid * entry / 20_000.).max(fee as f64 + 0.5);
            let center = mid * (1. + pressure.clamp(-30., 30.) / 10_000.);
            let buy = if pressure.abs() < entry * 0.5 {
                !self.prefer_ask
            } else {
                pressure > 0.
            };
            if buy {
                let price = ((center - half).floor() as Price).min(ask - 1)
                    - self.retreat(s, Side::Buy, o.tick, mid);
                if price > 0 {
                    return Proposal::Limit(Side::Buy, price, self.lot);
                }
            } else {
                let price = ((center + half).ceil() as Price).max(bid + 1)
                    + self.retreat(s, Side::Sell, o.tick, mid);
                if price <= 100_000_000 {
                    return Proposal::Limit(Side::Sell, price, self.lot);
                }
            }
            return Proposal::Wait;
        }
        let cost = -(lot.cash as f64) / lot.qty as f64;
        let sign = lot.qty.signum() as f64;
        let long = lot.qty > 0;
        let side = if long { Side::Sell } else { Side::Buy };
        let touch = if long { bid } else { ask };
        let stale = o.tick.saturating_sub(lot.since) >= self.span;
        let adverse = sign * pressure < -entry && sign * (mid - cost) < 0.;
        if (adverse || self.defensive) && (touch - b.mark).abs() * 100 <= 2 * b.mark {
            return Proposal::Cross {
                side,
                limit: touch,
                qty: lot.qty.abs(),
                tag: 0,
                rest: false,
            };
        }
        let margin = fee as f64 + 1.;
        let price = if long {
            let at = (bid + 1).max(ask - 1);
            if stale {
                at
            } else {
                at.max((cost + margin).ceil() as Price)
            }
        } else {
            let at = (ask - 1).min(bid + 1);
            if stale {
                at
            } else {
                at.min((cost - margin).floor() as Price)
            }
        };
        if !(1..=100_000_000).contains(&price) {
            return Proposal::Wait;
        }
        Proposal::Limit(side, price, lot.qty.abs())
    }

    /// In a drawdown a trader may need to trim, yet a thin book can make
    /// an urgent sale costly. Use only this observation. The forced exit
    /// schedule, profit-taking orders and the other side are unaffected.
    pub(in crate::dividend_lab) fn pace_sale(
        &mut self,
        o: &Observation,
        s: usize,
        request: Proposal,
    ) -> Proposal {
        let Proposal::Limit(Side::Sell, bound, qty) = request else {
            return request;
        };
        if !self.defensive || self.stats.paced_sells.is_none() {
            return request;
        }
        let book = &o.books[s];
        let depth = book.bids.iter().map(|l| l.qty).sum::<Qty>();
        if depth >= 3 * self.lot
            && (book.last * 100 >= book.mark * 99
                || depth * 3 >= book.asks.iter().map(|l| l.qty).sum::<Qty>())
        {
            return request;
        }
        let count = self.stats.paced_sells.as_mut().unwrap();
        if depth < self.lot {
            *count += 1;
            return Proposal::Wait;
        }
        // Retain our valuation floor and do not improve the visible ask.
        let Some(best) = book.best_ask() else {
            *count += 1;
            return Proposal::Wait;
        };
        let limit = best.max(bound);
        let slice = (depth / 6).max(1).min(qty);
        if limit != bound || slice < qty.min(self.lot) {
            *count += 1;
        }
        Proposal::Limit(Side::Sell, limit, slice)
    }

    /// Reserve is a willingness bound. A patient order starts at the near
    /// touch and may cross towards the end of this specific, non-renewing plan.
    pub(in crate::dividend_lab) fn stage(
        &self,
        o: &Observation,
        s: usize,
        budget: Budget,
        plan: Option<Intent>,
        proposal: Proposal,
    ) -> Proposal {
        let Proposal::Limit(side, bound, qty) = proposal else {
            return proposal;
        };
        if !self.adaptive.is_some_and(|x| x.patient) || self.style == Spread || self.defensive {
            return proposal;
        }
        let book = &o.books[s];
        let buy = side == Side::Buy;
        let (same, opposite) = if buy {
            (book.best_bid(), book.best_ask())
        } else {
            (book.best_ask(), book.best_bid())
        };
        let prior = plan.filter(|p| p.side == side);
        let waited = prior.map_or(0, |p| o.tick.saturating_sub(p.started));
        let left = prior.map_or(budget.left, |p| p.until.saturating_sub(o.tick));
        let delay = if matches!(self.style, Trend | Flow) {
            1
        } else {
            1 + (self.span / 100).min(2)
        };
        let step = 1 + i64::from(waited.min(4));
        let desired = if let Some(touch) = opposite {
            let surplus = if buy { bound - touch } else { touch - bound };
            let favorable = 10_000 * surplus >= touch * i64::from(self.stats.entry_bps);
            if left <= 1 || waited >= delay || favorable {
                touch
            } else if buy {
                (touch - 1).min(same.unwrap_or(book.last) + step)
            } else {
                (touch + 1).max(same.unwrap_or(book.last) - step)
            }
        } else if self.opening_income.is_some() {
            // Yesterday's one-tick improvement would pin the first print
            // to the previous close. Start partway to our own limit. An
            // actual opposing order must still cross this quote to trade.
            let fair = book.mark as f64 * (1. + self.revision(s) / 10_000.);
            let first = ((fair + bound as f64) * 0.5).round() as Price;
            if buy {
                same.map_or(first, |p| first.max(p + step))
            } else {
                same.map_or(first, |p| first.min(p - step))
            }
        } else {
            // There is no immediately executable price. Improve the near side
            // by a few ticks, instead of publishing the whole concession.
            let anchor = (book.last * 2 + book.mark + 1) / 3;
            let quote = same.unwrap_or(anchor);
            let near = if buy { quote + step } else { quote - step };
            near.clamp(anchor - step, anchor + step)
        };
        let p = if buy {
            bound.min(desired)
        } else {
            bound.max(desired)
        };
        if (1..=100_000_000).contains(&p) {
            Proposal::Limit(side, p, qty)
        } else {
            Proposal::Wait
        }
    }
}
