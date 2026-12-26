//! Optional trailing take-profit for private mandates. This is a separate
//! cost model from a trend trader's incremental lot. A successor values the
//! stock it inherits at the actual entry mark, then pays its own fills and fees.
use super::{profit, Assignment, Observation, Price, Proposal, Qty, Side, Start, Tick};
use bot_api::Fill;
use rand::{Rng, SeedableRng};
use rand_chacha::ChaCha8Rng;

pub const TRAIL_TAG: u64 = 1 << 59;

#[derive(Clone, Copy)]
struct Rule {
    arm: u32,
    pullback: u32,
    sell_pct: i64,
    life: Tick,
    wait: Tick,
}

#[derive(Clone, Copy)]
struct Trim {
    keep: Qty,
    until: Tick,
    resume: Tick,
}

#[derive(Default, Clone, Copy)]
struct Lot {
    qty: Qty,
    average: i128,
    peak: Price,
    when: Tick,
    trim: Option<Trim>,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Trailing {
    rule: Rule,
    lots: Vec<Lot>,
    observed: bool,
}

impl Trailing {
    pub(super) fn new(start: &Start, a: Assignment, pct: u32) -> Option<Box<Self>> {
        if pct == 0 || a.trading_only {
            return None;
        }
        // Only the preference stream of this operator, never a market draw.
        let mut rng = ChaCha8Rng::seed_from_u64(
            a.seed
                ^ 0xde5c_3465_914a_9dd3
                ^ (start.account_index as u64).wrapping_mul(0xe66a_07d3_b762_1193),
        );
        if rng.gen_range(0..100u32) >= pct {
            return None;
        }
        let rule = Rule {
            arm: rng.gen_range(700..=1800),
            pullback: rng.gen_range(150..=400),
            sell_pct: rng.gen_range(18..=40),
            life: rng.gen_range(50..=180),
            wait: rng.gen_range(180..=480),
        };
        let lots = start
            .rules
            .stocks
            .iter()
            .zip(&start.shares)
            .map(|(s, &qty)| Lot {
                qty,
                average: i128::from(s.initial_price) * profit::UNIT,
                ..Lot::default()
            })
            .collect();
        Some(Box::new(Self {
            rule,
            lots,
            observed: false,
        }))
    }

    pub(super) fn receive(&mut self, fills: &[Fill]) {
        if !self.observed {
            // Entry holdings already include any delivered fills of the former desk.
            self.observed = true;
            return;
        }
        for f in fills {
            let q = &mut self.lots[f.stock];
            if f.side == Side::Buy {
                q.average = profit::bought(q.average, q.qty, f, f.qty);
                q.qty += f.qty;
            } else {
                q.qty -= f.qty;
                if q.qty == 0 {
                    *q = Lot::default();
                }
            }
        }
    }

    pub(super) fn decide(
        &mut self,
        o: &Observation,
        s: usize,
        ordinary: Proposal,
        defensive: bool,
        fee: i64,
        minimum: i64,
    ) -> Proposal {
        let q = &mut self.lots[s];
        if defensive || q.qty <= 0 || q.qty != o.account.shares[s] {
            q.peak = 0;
            q.trim = None;
            return ordinary;
        }
        if q.trim.is_some_and(|v| o.tick >= v.resume) {
            q.trim = None;
            q.peak = 0;
        }
        let normal = matches!(ordinary, Proposal::Wait | Proposal::Limit(Side::Buy, _, _));
        let Some(bid) = profit::outside_bid(o, s) else {
            return if normal && q.trim.is_some() {
                Proposal::Wait
            } else {
                ordinary
            };
        };
        let cost = profit::cents(q.average);
        let gain = bid - minimum.max((bid * fee + 9999) / 10000) - cost;
        let r = self.rule;
        if q.trim.is_none() {
            if bid >= q.peak || o.tick.saturating_sub(q.when) > 2000 {
                q.peak = bid;
                q.when = o.tick;
            }
            if !normal
                || cost <= 0
                || q.peak <= 0
                || (q.peak - cost) * 10000 < cost * i64::from(r.arm)
                || (q.peak - bid) * 10000 < q.peak * i64::from(r.pullback)
                || gain * 10000 < cost * i64::from(r.arm / 2)
            {
                return ordinary;
            }
            let trim = ((q.qty * r.sell_pct) / 100).max(1);
            q.trim = Some(Trim {
                keep: q.qty - trim,
                until: o.tick + r.life,
                resume: o.tick + r.life + r.wait,
            });
        }
        let v = q.trim.unwrap();
        // Do not relabel a risk or signal sale. It also reduces the remaining
        // quantity to trim. A failed IOC leaves the actual shares unchanged.
        if !normal {
            return ordinary;
        }
        if o.tick >= v.until || q.qty <= v.keep || gain * 10000 < cost * i64::from(r.arm / 2) {
            return Proposal::Wait;
        }
        let visible = o.books[s]
            .bids
            .iter()
            .find(|b| b.price == bid)
            .map_or(0, |b| b.qty);
        let own: Qty = o
            .open_orders
            .iter()
            .filter(|v| v.stock == s && v.side == Side::Buy && v.price == bid)
            .map(|v| v.remaining)
            .sum();
        let qty = (q.qty - v.keep).min(visible - own);
        if qty <= 0 {
            return Proposal::Wait;
        }
        Proposal::Cross {
            side: Side::Sell,
            limit: bid,
            qty,
            tag: TRAIL_TAG | cost as u64,
            rest: false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::news_test_support::observation;

    fn test_agent() -> Trailing {
        Trailing {
            rule: Rule {
                arm: 1000,
                pullback: 300,
                sell_pct: 25,
                life: 70,
                wait: 200,
            },
            lots: vec![Lot {
                qty: 100,
                average: 10_000 * profit::UNIT,
                ..Lot::default()
            }],
            observed: false,
        }
    }

    fn fill(side: Side, qty: Qty, price: Price, fee: Price) -> Fill {
        Fill {
            order_id: 7,
            tick: 2,
            stock: 0,
            side,
            qty,
            price,
            fee,
            maker: false,
        }
    }

    fn choose(x: &mut Trailing, t: Tick, bid: Price, request: Proposal) -> Proposal {
        let mut o = observation(t, true);
        o.account.shares[0] = x.lots[0].qty;
        o.books[0].bids[0].price = bid;
        o.books[0].bids[0].qty = 12;
        x.decide(&o, 0, request, false, 2, 1)
    }

    #[test]
    fn real_pullback_and_a_profitable_visible_bid_are_required() {
        let mut x = test_agent();
        x.receive(&[fill(Side::Buy, 9, 9000, 9)]);
        assert_eq!(x.lots[0].qty, 100);
        assert!(matches!(
            choose(&mut x, 1, 12000, Proposal::Wait),
            Proposal::Wait
        ));
        assert!(matches!(
            choose(&mut x, 2, 11850, Proposal::Wait),
            Proposal::Wait
        ));
        assert!(matches!(
            choose(&mut x, 3, 10400, Proposal::Wait),
            Proposal::Wait
        ));
        let ordinary = Proposal::Limit(Side::Sell, 11500, 4);
        assert!(matches!(
            choose(&mut x, 4, 11500, ordinary),
            Proposal::Limit(Side::Sell, 11500, 4)
        ));
        let check = |p| matches!(p,Proposal::Cross{side:Side::Sell,limit:11500,qty:12,tag,rest:false}if tag==TRAIL_TAG|10000);
        assert!(check(choose(&mut x, 5, 11500, Proposal::Wait)));
        assert!(check(choose(&mut x, 6, 11500, Proposal::Wait)));
        x.receive(&[fill(Side::Sell, 21, 11500, 49)]);
        assert!(matches!(
            choose(&mut x, 7, 11500, Proposal::Wait),
            Proposal::Cross { qty: 4, .. }
        ));
        x.receive(&[fill(Side::Sell, 4, 11500, 10)]);
        assert!(matches!(
            choose(&mut x, 8, 11450, Proposal::Limit(Side::Buy, 11000, 8)),
            Proposal::Wait
        ));
        assert!(matches!(
            choose(&mut x, 276, 11450, Proposal::Limit(Side::Buy, 11000, 8)),
            Proposal::Limit(Side::Buy, _, 8)
        ));
    }

    #[test]
    fn new_cost_includes_fees_and_a_flat_position_forgets_the_previous_peak() {
        let mut x = test_agent();
        x.receive(&[]);
        x.receive(&[fill(Side::Buy, 100, 12000, 401)]);
        assert_eq!(profit::cents(x.lots[0].average), 11003);
        choose(&mut x, 1, 15000, Proposal::Wait);
        x.receive(&[fill(Side::Sell, 200, 13500, 800)]);
        assert_eq!(x.lots[0].peak, 0);
        x.receive(&[fill(Side::Buy, 5, 12000, 15)]);
        assert_eq!(profit::cents(x.lots[0].average), 12003);
        assert!(matches!(
            choose(&mut x, 2, 13000, Proposal::Wait),
            Proposal::Wait
        ));
    }
}
