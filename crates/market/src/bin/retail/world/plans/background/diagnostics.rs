//! Order-book inspection for --audit --plan-detail only. No trading decisions here.
use super::*;

#[derive(Clone, Default, Serialize)]
pub(super) struct Audit {
    // Clock, ten-second slot, side, due and unpaid, external lots inside and outside.
    deadlines: Vec<[i64; 6]>,
    // Half-second, price, move since previous print, taker and maker classes.
    // Keep the first trade to reach each extremum, even if it is revisited.
    high: Option<[i64; 5]>,
    low: Option<[i64; 5]>,
    #[serde(skip)]
    last: Option<i64>,
}

impl Audit {
    pub(super) fn deadline(
        &mut self,
        w: &World,
        i: usize,
        step: usize,
        time: usize,
        p: &Execution,
    ) {
        let Some(&[at, side, due]) = p.schedule.ioc.get(p.next) else {
            return;
        };
        if at != time as i64 {
            return;
        }
        let s = side as usize;
        let other = if s == 0 { Sell } else { Buy };
        let mut quantities = [0; 2];
        let limit = p.limit(w.book.last, i, s, time);
        for (px, qty, _) in w.book.price_levels(other) {
            let mut external = qty;
            for j in [1 - s, 3 - s, 5 - s] {
                if px == p.quote[j].price {
                    external -= (p.quote[j].until - p.used(w, i, j)).max(0);
                }
            }
            assert!(external >= 0);
            let beyond = SIGNS[s] * (px - limit) > 0;
            quantities[usize::from(beyond)] += external;
        }
        self.deadlines.push([
            i as i64,
            (step % 120 / 20) as i64,
            side,
            due - p.filled[s],
            quantities[0],
            quantities[1],
        ]);
    }

    pub(super) fn trades(&mut self, w: &World, retail: usize, step: usize) {
        let kind = |account: usize| -> i64 {
            if account == 0 {
                return 6;
            }
            if account <= retail {
                return 4;
            }
            if account <= w.population {
                return 5;
            }
            let seat = account - w.population - 1;
            if seat < 4 {
                seat as i64
            } else {
                let (_, leg) = execution::owner(seat - 4);
                7 + (execution::mandate(leg) / 2) as i64
            }
        };
        for trade in &w.book.tape {
            let px = trade.price;
            let change = px - self.last.replace(px).unwrap_or(w.bar.o);
            let sample = [
                (step % 120) as i64,
                px,
                change,
                kind(trade.taker as usize),
                kind(trade.maker as usize),
            ];
            if px > self.high.map_or(w.bar.o, |v| v[1]) {
                self.high = Some(sample)
            }
            if px < self.low.map_or(w.bar.o, |v| v[1]) {
                self.low = Some(sample)
            }
        }
    }
}

// Scan once per audited slot, after all trades and before expiring the
// closing plans. Includes queues with no open order (e.g. stale seat ids).
pub(super) fn curve_queues(w: &World, plans: &[Execution; 4]) -> Result<()> {
    let mut actual = [[0_i64; execution::MAX_LEGS]; 4];
    for order in w.book.resting_orders() {
        let Some(index) = (order.account as usize).checked_sub(w.population + 5) else {
            continue;
        };
        let (i, leg) = execution::owner(index);
        ensure!(
            leg < execution::MAX_LEGS
                && execution::seat(w, i, leg) == order.account as usize
                && order.id == w.a[order.account as usize].order
                && (order.side == Buy) == (leg % 2 == 0)
                && order.price == plans[i].quote[leg].price
                && actual[i][leg] == 0,
            "unexpected curve order {}",
            order.id
        );
        actual[i][leg] = order.qty;
    }
    for (i, p) in plans.iter().enumerate() {
        for (leg, &lots) in actual[i].iter().enumerate() {
            ensure!(
                lots == (p.quote[leg].until - p.used(w, i, leg)).max(0),
                "curve queue and account disagree {i}/{leg}"
            );
        }
    }
    Ok(())
}
