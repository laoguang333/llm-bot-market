//! Shared matching, account settlement, and branch bookkeeping.
use super::*;

impl World {
    pub(super) fn new(seed: u64) -> Self {
        Self {
            measured: None,
            fills: Vec::new(),
            book: StockMarket::new(START, 1),
            a: vec![Account::default(); N + 1],
            history: vec![Bar::new(START)],
            bar: Bar::default(),
            seq: 0,
            expiry: [0; LIFE],
            clock: 0,
            rng: ChaCha8Rng::seed_from_u64(seed),
            context: None,
            fixed_price: None,
            periods: Default::default(),
            population: N,
            probe: Default::default(),
            trader_volume: 0,
            trader_passive: 0,
            far_passive: 0,
            grid_expiry: 0,
        }
    }
    pub(super) fn branch(&self) -> Self {
        let mut book = StockMarket::new(self.book.last, 1);
        // Resting orders iterate in FIFO order within each price.
        for order in self.book.resting_orders() {
            book.add(order.clone());
        }
        let mut history = Vec::with_capacity(self.history.len() + 512);
        history.extend_from_slice(&self.history);
        Self {
            measured: None,
            fills: Vec::new(),
            book,
            a: self.a.clone(),
            history,
            bar: Bar::default(),
            seq: self.seq,
            expiry: self.expiry,
            clock: self.clock,
            rng: self.rng.clone(),
            context: self.context,
            fixed_price: self.fixed_price,
            periods: self.periods,
            population: self.population,
            probe: Default::default(),
            trader_volume: self.trader_volume,
            trader_passive: self.trader_passive,
            far_passive: self.far_passive,
            grid_expiry: self.grid_expiry,
        }
    }
    pub(super) fn audit(&self) {
        assert_eq!(self.a.iter().map(|a| a.ledger).sum::<i64>(), 0);
        assert_eq!(self.a.iter().map(|a| a.pos).sum::<i64>(), 0);
        if let (Some(b), Some(a)) = (self.book.best(Buy), self.book.best(Sell)) {
            assert!(b < a);
        }
        for o in self.book.resting_orders() {
            assert_eq!(o.id, self.a[o.account as usize].order);
        }
    }
    pub(super) fn submit(&mut self, i: usize, n: i64, limit: i64, rest: bool, why: Reason) {
        let timer = self.probe.start();
        // Experimental fixed-price auction. Do not manufacture willingness:
        // a bid below the price or an offer above it cannot participate.
        let limit = if let Some(price) = self.fixed_price {
            if (n > 0 && limit < price) || (n < 0 && limit > price) {
                return;
            }
            price
        } else {
            limit
        };
        let t = self.history.len();
        let side = if n > 0 { Buy } else { Sell };
        // A paired diagnostic temporarily withholds marketable sell orders from
        // underwater retail longs. Resting orders and other accounts still trade.
        if n < 0
            && i > 0
            && i <= self.population
            && self
                .measured
                .as_ref()
                .and_then(|f| f.release.as_ref())
                .is_some_and(|r| {
                    r.defer
                        && (!r.pure_exit_only || -n <= self.a[i].pos)
                        && r.initial_losers
                            .as_ref()
                            .is_none_or(|v| v[i] == Some(self.a[i].entered))
                })
            && self.a[i].pos > 0
            && self.a[i].pnl(self.book.last) < 0.
            && self.book.best(Buy).is_some_and(|bid| bid >= limit)
        {
            return;
        }
        let j = usize::from(n < 0);
        let mut left = n.abs();
        let before_order = self.a[i].pos;
        let mut prior = self.book.last;
        self.book.take_into(
            side,
            Some(limit),
            left,
            i as u32,
            self.clock as u32,
            |_, q| q,
            &mut self.fills,
        );
        for f in &self.fills {
            let maker = f.account as usize;
            assert_ne!(maker, i);
            if let Some(flow) = &mut self.measured {
                if let Some(test) = &mut flow.spillover {
                    if i > 0
                        && n > 0
                        && why != Reason::Margin
                        && self.a[i].pos < 0
                        && self.a[i].pnl(f.price) < 0.
                    {
                        test.covered_loss += (-self.a[i].pos).min(f.qty);
                    }
                    if i > 0 && n < 0 && why != Reason::Margin {
                        let k = usize::from(!Spillover::treated(i));
                        test.sold[k] += f.qty;
                        if why == Reason::Guard {
                            test.guarded[k] += f.qty;
                        }
                        if self.a[i].pos > 0 && self.a[i].pnl(f.price) < 0. {
                            test.lost[k] += self.a[i].pos.min(f.qty);
                        }
                    }
                }
                if let Some(desk) = &mut flow.makers {
                    if maker > desk.retail && maker <= self.population {
                        desk.lots[1 - j] += f.qty;
                        if i == 0 && j == 0 {
                            desk.lots[4] += f.qty;
                        }
                    }
                    if i > desk.retail && i <= self.population {
                        desk.lots[2 + j] += f.qty;
                    }
                    if i > 0
                        && i <= desk.retail
                        && why != Reason::Margin
                        && self.a[i].pos * n < 0
                        && self.a[i].pnl(f.price) < 0.
                    {
                        desk.retail_loss[j] += self.a[i].pos.abs().min(f.qty);
                    }
                }
                if let Some(s) = &mut flow.support {
                    if n < 0 && (1..=self.population).contains(&maker) && f.price < s.stop {
                        let covered = (-self.a[maker].pos).clamp(0, f.qty);
                        s.cover_shorts += covered;
                        s.open_longs += f.qty - covered;
                        if f.id <= s.last_order {
                            s.old_fills += f.qty;
                        } else {
                            s.new_fills += f.qty;
                        }
                    }
                }
                if let Some(r) = &mut flow.release {
                    let a = &self.a[i];
                    if why == Reason::Profit {
                        r.profit_orders[j] += f.qty.min(a.pos.abs());
                    }
                    if i > 0 && n < 0 && a.pos > 0 && a.pnl(f.price) < 0. {
                        let closed = a.pos.min(f.qty);
                        if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                            r.high_loss += closed;
                        }
                        if r.solvent_at_stop.get(i).copied().flatten().is_some_and(
                            |(entry, cost)| entry == a.entered && (f.price as f32) < cost,
                        ) {
                            r.new_loss += closed;
                            if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                                r.high_new_loss += closed;
                            }
                            r.new_sellers.insert(i);
                        }
                    }
                }
                let seller = if n < 0 { i } else { maker };
                if let Some(episode) = &mut flow.episode {
                    let buyer = if n > 0 { i } else { maker };
                    episode.observe(buyer, n > 0, self.a[buyer].pos, f.qty);
                    if n > 0 && seller > 0 {
                        episode.passive_short += f.qty - self.a[seller].pos.clamp(0, f.qty);
                    }
                    if i == 0 {
                        episode.whale_notional += f.qty * f.price;
                    }
                }
                if seller != 0 && seller <= self.population {
                    let a = &self.a[seller];
                    let closing = a.pos.clamp(0, f.qty);
                    flow.closed_longs += closing;
                    if (f.price as f32) > a.avg {
                        flow.profitable_longs += closing;
                    }
                }
                if i > 0
                    && i <= self.population
                    && n > 0
                    && self.a[i].pos <= 0
                    && self.a[i].pos + f.qty > 0
                {
                    flow.entrants.insert(i);
                }
            }
            let a = &mut self.a[i];
            let close = if a.pos * n < 0 {
                f.qty.min(a.pos.abs())
            } else {
                0
            };
            if i > self.population || maker > self.population {
                self.trader_volume += f.qty;
                if maker > self.population {
                    self.trader_passive += f.qty;
                    if self
                        .context
                        .is_some_and(|ctx| (f.price - prior).abs() > ctx.unit as i64)
                    {
                        self.far_passive += f.qty;
                    }
                }
            }
            prior = f.price;
            if i == 0 {
                self.bar.whale += n.signum() * f.qty;
            } else if i <= self.population {
                self.bar.close[j] += close;
                if a.pnl(f.price) < 0. {
                    self.bar.loss[j] += close;
                }
                if why == Reason::Guard {
                    self.bar.stop[j] += close;
                }
                if why == Reason::Margin {
                    self.bar.forced[j] += close;
                }
                self.bar.open[j] += f.qty - close;
                if f.qty > close && !a.post_opened[j] {
                    self.bar.first[j] += 1;
                    a.post_opened[j] = true;
                }
            }
            let signed = n.signum() * f.qty;
            if let Some(trace) = &mut self.bar.trace {
                if i == 0 || maker == 0 {
                    trace.whale_fill(f.price);
                    if maker == 0 {
                        self.bar.whale -= signed;
                        trace.passive += f.qty;
                    }
                }
                if i != 0 && i <= self.population && f.qty > close {
                    if before_order == 0 {
                        trace.fresh[j] += f.qty;
                    } else if before_order * n < 0 {
                        trace.reversal[j] += f.qty - close;
                    } else {
                        trace.add[j] += f.qty;
                    }
                }
            }
            if let Some(ctx) = self.context.filter(|c| c.memory) {
                ctx.observe(a, signed, f.price, t);
                ctx.observe(&mut self.a[maker], -signed, f.price, t);
            }
            self.a[i].fill(signed, f.price, t);
            self.a[maker].fill(-signed, f.price, t);
            self.bar.v += f.qty;
            self.bar.h = self.bar.h.max(f.price);
            self.bar.l = self.bar.l.min(f.price);
            self.bar.c = f.price;
            left -= f.qty;
        }
        if rest && left > 0 {
            self.seq += 1;
            self.book.add(Resting {
                id: self.seq,
                account: i as u32,
                side,
                price: limit,
                qty: left,
                reserve_per_share: 0,
            });
            self.a[i].order = self.seq;
            if i != 0 && i <= self.population {
                self.expiry[self.clock % LIFE] = self.seq;
            }
        }
        lab::Probe::add(timer, &mut self.probe.matching);
    }
}
