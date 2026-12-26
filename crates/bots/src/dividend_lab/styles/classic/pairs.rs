//! Cash-only relative value. Sell some of a rich holding, wait for actual
//! fills, then spend at most the net proceeds on the cheaper stock.
use super::{
    cross, Costs, Fill, Money, Observation, Price, Proposal, Qty, Reason, Sheet, Side, Tick,
};

#[derive(Default)]
#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
pub(super) struct Rotation {
    active: Option<Switch>,
    blocked: Option<Tick>,
}

#[cfg_attr(feature = "dividend-branch-audit", derive(Clone))]
struct Switch {
    rich: usize,
    cheap: usize,
    day: Tick,
    target: Qty,
    sold: Qty,
    bought: Qty,
    balance: Money,
    center: f64,
    sigma: f64,
    reversing: bool,
}

impl Rotation {
    pub(super) fn fill(&mut self, f: &Fill, tagged: bool) {
        let Some(p) = &mut self.active else {
            return;
        };
        match (f.stock, f.side) {
            (s, Side::Sell) if s == p.rich && tagged => {
                p.sold += f.qty;
                p.balance += f.price * f.qty - f.fee;
            }
            (s, Side::Buy) if s == p.cheap && tagged => {
                p.bought += f.qty;
                p.balance -= f.price * f.qty + f.fee;
            }
            (s, Side::Sell) if s == p.cheap => {
                p.bought = (p.bought - f.qty).max(0);
                // A cash call can sell the cheap leg outside this strategy.
                p.reversing = true;
            }
            (s, Side::Buy) if s == p.rich && tagged => p.sold -= f.qty,
            _ => (),
        }
    }

    pub(super) fn decide(
        &mut self,
        o: &Observation,
        sheet: &Sheet,
        day: Tick,
        costs: Costs,
        slow: bool,
        defensive: bool,
    ) -> (usize, Proposal) {
        let threshold = if slow { 2.1 } else { 1.7 };
        if let Some(p) = &mut self.active {
            if p.sold == 0 && p.bought == 0 {
                if p.reversing {
                    self.blocked = Some(day);
                }
                self.active = None;
            } else {
                return p.next(o, costs, day, threshold, defensive);
            }
        }
        if defensive || self.blocked == Some(day) {
            return (0, Proposal::Wait);
        }
        // Consider the two strongest positively correlated pairs. No access
        // to the dividend relationships, sector factors or future rotation.
        for pair in sheet.pairs.iter().take(2) {
            let rich_a =
                o.books[pair.a].last as f64 / o.books[pair.b].last as f64 > pair.center.exp();
            let (rich, cheap, center) = if rich_a {
                (pair.a, pair.b, pair.center)
            } else {
                (pair.b, pair.a, -pair.center)
            };
            let (Some(bid), Some(ask)) = (o.books[rich].best_bid(), o.books[cheap].best_ask())
            else {
                continue;
            };
            let z = ((bid as f64 / ask as f64).ln() - center) / pair.sigma;
            let target = (o.account.sellable[rich] / 3).min(o.account.equity.max(0) / 20 / bid);
            // Allow for fees on both the rotation and its reversal.
            let friction =
                2. * (costs.fee(bid) as f64 / bid as f64 + costs.fee(ask) as f64 / ask as f64);
            if z < threshold
                || z >= 3.5
                || z * pair.sigma <= friction
                || target == 0
                || target * (bid - costs.fee(bid)) < ask + costs.fee(ask)
            {
                continue;
            }
            self.active = Some(Switch {
                rich,
                cheap,
                day,
                target,
                sold: 0,
                bought: 0,
                balance: 0,
                center,
                sigma: pair.sigma,
                reversing: false,
            });
            return (rich, cross(Side::Sell, bid, target, Reason::RotateOut));
        }
        (0, Proposal::Wait)
    }
}

impl Switch {
    fn z(&self, rich: Price, cheap: Price) -> f64 {
        ((rich as f64 / cheap as f64).ln() - self.center) / self.sigma
    }

    fn next(
        &mut self,
        o: &Observation,
        costs: Costs,
        day: Tick,
        threshold: f64,
        defensive: bool,
    ) -> (usize, Proposal) {
        let rich = &o.books[self.rich];
        let cheap = &o.books[self.cheap];
        let z = self.z(rich.last, cheap.last);
        // Keep the entry model frozen. Re-fitting it after a divergence
        // could manufacture convergence, especially during a strong trend.
        self.reversing |= defensive
            || !(0.25..3.5).contains(&z)
            || day - self.day >= 10
            || (day > self.day && self.bought == 0);
        if self.reversing {
            if self.bought > 0 {
                let sale = cheap
                    .best_bid()
                    .filter(|p| p * 100 >= cheap.last * 97)
                    .map_or(Proposal::Wait, |bid| {
                        cross(Side::Sell, bid, self.bought, Reason::ReverseOut)
                    });
                return (self.cheap, sale);
            }
            let restore = rich
                .best_ask()
                .filter(|p| p * 100 <= rich.last * 103)
                .map_or(Proposal::Wait, |ask| {
                    cross(Side::Buy, ask, self.sold, Reason::ReverseIn)
                });
            return (self.rich, restore);
        }
        if day == self.day {
            if let Some(ask) = cheap.best_ask() {
                let affordable = self.balance / (ask + costs.fee(ask));
                if affordable > 0 {
                    if self.z(rich.last, ask) > 0.25 {
                        return (
                            self.cheap,
                            cross(Side::Buy, ask, affordable, Reason::RotateIn),
                        );
                    }
                    return (self.cheap, Proposal::Wait);
                }
                if let Some(bid) = rich.best_bid() {
                    if self.sold < self.target && (threshold..3.5).contains(&self.z(bid, ask)) {
                        return (
                            self.rich,
                            cross(Side::Sell, bid, self.target - self.sold, Reason::RotateOut),
                        );
                    }
                }
            }
        }
        (self.rich, Proposal::Wait)
    }
}
