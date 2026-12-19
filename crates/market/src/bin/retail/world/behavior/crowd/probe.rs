//! Test harness only. Record the request after the broker checks, before
//! crossing the spread. Neither the recorder nor the gates exist in the game.
use super::*;

#[derive(Deserialize, Serialize, Clone, Copy, PartialEq, Eq, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub(in crate::retail::world) enum Block {
    #[default]
    None,
    BuyChase,
    RecentExits,
    LongStops,
    SellChase,
}

#[derive(Clone, Default)]
pub(in crate::retail::world) struct Probe {
    pub bar: usize,
    pub block: Block,
    pub start: usize,
    // Crowd opportunities, eligible, upward trigger, buy orders, intended
    // buy lots and intended sell lots. The last three exclude withheld orders.
    pub demand: [i64; 6],
    pub withheld: i64,
    // Each chasing buyer enters flat via IOC and can only trim or close.
    // (entry bar, exit bar, reason, filled lots). Only in-session entries.
    pub exits: Vec<[usize; 4]>,
    origin: Vec<Option<usize>>,
    // Most recent decisions while long, respectively at any mark and at a loss.
    // Only allocated for a dedicated replay of the original market.
    pub checks: Vec<[usize; 2]>,
    pub stops: Vec<[usize; 3]>,
}

impl Probe {
    pub fn new(retail: usize) -> Box<Self> {
        Box::new(Self {
            origin: vec![None; retail + 1],
            ..Default::default()
        })
    }

    pub(super) fn opportunity(&mut self, id: usize, seat: &Seat, signal: Signal, own: Wallet) {
        if own.position > 0 && !self.checks.is_empty() {
            self.checks[id][0] = self.bar;
            if own.gain < 0. {
                self.checks[id][1] = self.bar;
            }
        }
        self.demand[0] += 1;
        if own.position == 0 && own.cap > 0 && seat.cooldown == 0 {
            self.demand[1] += 1;
            // A zero coin accepts any positive impulse. Reuse the exact
            // trigger, without consuming a draw or changing the live seat.
            if let Some(r) = seat.clone().choose(signal, own, [0; 4]) {
                self.demand[2] += i64::from(r.why == Motive::Chase && r.signed > 0);
            }
        }
    }

    pub(super) fn withhold(&mut self, id: usize, r: &Request) -> bool {
        let buy = r.signed > 0;
        if !self.checks.is_empty() && !buy && r.why == Motive::Stop {
            if let Some(opened) = self.origin[id] {
                self.stops
                    .push([opened, self.bar, r.signed.unsigned_abs() as usize]);
            }
        }
        let skip = match self.block {
            Block::None => false,
            Block::BuyChase => buy && r.why == Motive::Chase,
            Block::SellChase => !buy && r.why == Motive::Chase,
            Block::LongStops => !buy && r.why == Motive::Stop,
            Block::RecentExits => {
                !buy && matches!(r.why, Motive::Stop | Motive::Bank | Motive::Rotate)
                    && self.origin[id].is_some_and(|b| (self.start - 6..self.start).contains(&b))
            }
        };
        if skip {
            self.withheld += r.signed.abs();
        } else if r.why == Motive::Chase {
            self.demand[3] += i64::from(buy);
            self.demand[if buy { 4 } else { 5 }] += r.signed.abs();
        }
        skip
    }

    pub(super) fn settle(&mut self, id: usize, why: Motive, before: i64, after: i64) {
        if before == after {
            return;
        }
        if why == Motive::Chase && after > 0 {
            self.origin[id] = Some(self.bar);
        } else if let Some(opened) = self.origin[id] {
            self.exits
                .push([opened, self.bar, why as usize, (before - after) as usize]);
            if after == 0 {
                self.origin[id] = None;
            }
        }
    }
}

// Counts are quantities of surviving lots, never a count of distinct people.
// Do not use mark-to-market loss as a substitute for the strategy's stop order.
#[derive(Serialize, Default)]
pub(in crate::retail::world) struct Review {
    at: usize,
    age: usize,
    held: i64,
    unseen: i64,
    loss: i64,
    loss_unseen: i64,
    loss_never_seen_at_loss: i64,
    stop: i64,
    stop_unseen: i64,
    stop_never_seen_at_loss: i64,
}

impl Crowd {
    pub(in crate::retail::world) fn review(&self, w: &World, at: usize, age: usize) -> Review {
        let p = self.probe.as_ref().unwrap();
        let mut out = Review {
            at,
            age,
            ..Default::default()
        };
        for (id, origin) in p.origin.iter().enumerate() {
            if !origin.is_some_and(|b| (at - 6..at).contains(&b)) {
                continue;
            }
            let seat = self.seats[id].as_ref().unwrap();
            let own = seat.wallet(&w.a[id], w.book.last);
            let [last, last_loss] = p.checks[id];
            out.held += own.position;
            out.unseen += own.position * i64::from(last < at);
            if own.gain >= 0. {
                continue;
            }
            out.loss += own.position;
            out.loss_unseen += own.position * i64::from(last < at);
            out.loss_never_seen_at_loss += own.position * i64::from(last_loss < at);
            // Stop and margin precede all random choices. Ask a private copy
            // at the completed boundary, never submit or assume a fill.
            let signal = self.tape.read(seat.lag);
            if let Some(order) = seat.clone().choose(signal, own, [u32::MAX; 4]) {
                if order.why == Motive::Stop {
                    let qty = -order.signed;
                    out.stop += qty;
                    out.stop_unseen += qty * i64::from(last < at);
                    out.stop_never_seen_at_loss += qty * i64::from(last_loss < at);
                }
            }
        }
        out
    }
}

#[test]
fn omissions_leave_other_accounts_directions_and_margin_calls_alone() {
    let mut p = Probe::new(4);
    let ask = |why| Request {
        why,
        signed: -3,
        limit: 1,
    };
    let bid = Request {
        signed: 5,
        why: Motive::Chase,
        limit: 100,
    };
    assert!(!p.withhold(1, &bid));
    assert_eq!(p.demand[3..], [1, 5, 0]);
    p.bar = 5;
    p.settle(1, Motive::Chase, 0, 5);
    p.bar = 6;
    p.settle(2, Motive::Chase, 0, 4);
    p.bar = 8;
    p.settle(2, Motive::Bank, 4, 3);
    p.start = 12;
    p.bar = 12;
    p.settle(3, Motive::Chase, 0, 3);
    p.block = Block::RecentExits;
    assert!(!p.withhold(1, &ask(Motive::Stop)));
    assert!(p.withhold(2, &ask(Motive::Stop)));
    assert!(!p.withhold(2, &ask(Motive::Margin)));
    assert!(!p.withhold(3, &ask(Motive::Bank)));
    assert!(!p.withhold(4, &ask(Motive::Rotate)));
    p.block = Block::BuyChase;
    assert!(p.withhold(4, &bid));
    assert!(!p.withhold(4, &ask(Motive::Chase)));
    p.settle(2, Motive::Stop, 3, 0);
    p.settle(2, Motive::BidOffer, 0, 2);
    p.settle(2, Motive::Stop, 2, 0);
    assert_eq!(
        p.exits,
        [
            [6, 8, Motive::Bank as usize, 1],
            [6, 12, Motive::Stop as usize, 3]
        ]
    );
    assert_eq!(p.withheld, 8);
}
