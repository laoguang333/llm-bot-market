//! Change only the reference time for ordinary limit orders. The four
//! historical plans, opinion updates, order lifetimes, activity feedback
//! and customer RNG keep their original clocks.
use super::*;

#[derive(Clone, Copy, Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Mode {
    Aligned,
    Shifted,
    Staggered,
}

pub(super) const MODES: [Mode; 3] = [Mode::Aligned, Mode::Shifted, Mode::Staggered];

// Six offsets at ten-second intervals. Each needs its last complete close
// and the close three minutes before it for the normal live_fraction rule.
// At a fork, reconstruct the past exclusively from already completed bars.
#[derive(Clone)]
pub(super) struct Reference {
    mode: Mode,
    closes: [i64; 24],
    prices: [(i64, u32); 6],
    lo: u32,
    hi: u32,
    unit: i64,
}

impl Reference {
    pub(super) fn from_game(g: &Game<'_>, mode: Mode) -> Self {
        Self::from_completed(
            &g.live.market,
            mode,
            &g.player.chart.candles[..g.step / BAR],
        )
    }

    pub(super) fn from_completed(m: &Historical<'_>, mode: Mode, bars: &[[i64; 5]]) -> Self {
        let complete = bars.len();
        let mut closes = [0; 24];
        for i in (complete - 23)..=complete {
            closes[i % 24] = bars[i - 1][3];
        }
        Self {
            mode,
            closes,
            prices: [(0, 0); 6],
            lo: m.job.quote_floor.unwrap(),
            hi: m.job.live_quotes.unwrap(),
            unit: m.s.unit().round() as i64,
        }
    }

    fn group(&self, id: usize) -> usize {
        match self.mode {
            Mode::Aligned => 0,
            Mode::Shifted => 3,
            // A fixed permutation of account numbers. No order randomness
            // or predictive information goes into the phase assignment.
            Mode::Staggered => {
                ((u64::from((id as u32).wrapping_mul(0x9e37_79b9)) * 6) >> 32) as usize
            }
        }
    }
}

impl clock::QuoteClock for Reference {
    fn observe(&mut self, at: usize, before: i64, after: i64) {
        let n = at / BAR;
        if at.is_multiple_of(BAR) {
            self.closes[n % 24] = before;
        }
        for (phase, pair) in self.prices.iter_mut().enumerate() {
            let open_at = (n + 24 - (n + 6 - phase) % 6) % 24;
            let open = self.closes[open_at];
            let older = self.closes[(open_at + 6) % 24];
            *pair = (
                open,
                clock::live_fraction(self.lo, self.hi, self.unit, open, older, after),
            );
        }
    }

    fn reference(&self, id: usize) -> Option<(i64, u32)> {
        Some(self.prices[self.group(id)])
    }
}

// Natural no-player jumps, by half-second within the minute. Keep missing
// quotes separate: a missing bid or ask cannot imply a zero price change.
#[derive(Clone, Copy, Default, Serialize)]
struct Bin {
    slots: usize,
    valid: usize,
    absolute_mid2: i64,
    jumps_4: usize,
    lots: i64,
}

struct Natural {
    previous: Option<i64>,
    bins: [Bin; 120],
}

impl Participant for Natural {
    fn observe(&mut self, w: &World, step: usize) {
        let now = w.book.best(Buy).zip(w.book.best(Sell)).map(|(b, a)| b + a);
        if step >= 24 * 120 {
            let bin = &mut self.bins[step % 120];
            bin.slots += 1;
            if let (Some(a), Some(b)) = (self.previous, now) {
                let change = (b - a).abs();
                bin.valid += 1;
                bin.absolute_mid2 += change;
                bin.jumps_4 += usize::from(change >= 8);
            }
            bin.lots += w.book.tape.iter().map(|e| e.qty).sum::<i64>();
        }
        self.previous = now;
    }
}

pub(super) fn natural(g: &Game<'_>, mode: Mode) -> Result<Value> {
    let mut branch = g.live.fork();
    let mut actor = Natural {
        previous: None,
        bins: [Bin::default(); 120],
    };
    let mut reference = Reference::from_game(g, mode);
    branch.drive_priced(g.step, END, &mut actor, &mut reference)?;
    let w = &branch.market.s.w;
    if branch.market.job.audit {
        w.audit();
        ensure!(
            w.a[0].pos == 0 && w.a[0].ledger == 0,
            "unexpected operator in natural path"
        );
        if let Some(c) = &branch.market.crowd {
            c.audit(w)?;
        }
    }
    Ok(
        json!({"quote":mode,"crowd":branch.market.crowd.is_some(),"last":w.book.last,"bins":&actor.bins[..]}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use clock::QuoteClock;
    #[test]
    fn shifted_and_staggered_quotes_only_use_prior_completed_prices() {
        let mut r = Reference {
            mode: Mode::Staggered,
            closes: [1000; 24],
            prices: [(0, 0); 6],
            unit: 4,
            lo: 50,
            hi: 100,
        };
        let mut groups = [0; 6];
        for id in 1..=4000 {
            groups[r.group(id)] += 1;
        }
        assert!(groups.iter().all(|&n| (655..680).contains(&n)));
        for k in 24..155 {
            r.observe(k * BAR, k as i64 + 1000, k as i64 + 1012);
            for phase in 0..6 {
                let t = k - (k + 6 - phase) % 6;
                let close = |i: usize| if i < 24 { 1000 } else { i as i64 + 1000 };
                assert_eq!(
                    r.prices[phase],
                    (
                        close(t),
                        clock::live_fraction(50, 100, 4, close(t), close(t - 18), k as i64 + 1012)
                    )
                );
            }
            r.observe(k * BAR + 1, 5000, 5000);
            assert!(r.prices.iter().all(|&(v, p)| v < 5000 && p == 50));
            r.mode = Mode::Shifted;
            assert_eq!(r.reference(10), Some(r.prices[3]));
            r.mode = Mode::Aligned;
            assert_eq!(r.reference(10), Some(r.prices[0]));
        }
    }
}
