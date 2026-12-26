//! Public history is frozen under each book's existing mark lock on the
//! first tick of the next session. Even the slowest account has passed the
//! previous trading close by then. There is no shared end-of-day barrier.
use super::{Bar, StockMarket, BAR};
use crate::{config::Config, engine::Shared};
use anyhow::{ensure, Result};
use bot_api::{DividendBar, DividendHistory, Price, Tick};
use std::sync::{Arc, OnceLock};

pub struct DailyTape {
    period: Tick,
    closed: Tick,
    days: Vec<[OnceLock<Option<DividendBar>>; 5]>,
    // A trial may cross a close. Never publish its bars to a main-line slot.
    #[cfg(feature = "dividend-branch-audit")]
    trial:
        parking_lot::RwLock<Option<std::collections::BTreeMap<(Tick, usize), Option<DividendBar>>>>,
}

impl DividendHistory for DailyTape {
    fn period(&self) -> Tick {
        self.period
    }

    fn bar(&self, stock: usize, day: Tick) -> Option<DividendBar> {
        let slot = self.days.get(day as usize)?.get(stock)?;
        #[cfg(feature = "dividend-branch-audit")]
        if slot.get().is_none() {
            return *self.trial.read().as_ref()?.get(&(day, stock))?;
        }
        *slot.get()?
    }
}

impl DailyTape {
    #[cfg(feature = "dividend-branch-audit")]
    pub(crate) fn start_trial(&self) -> Tick {
        let old = self.trial.write().replace(Default::default());
        assert!(old.is_none());
        self.period - self.closed
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub(crate) fn end_trial(&self) {
        assert!(self.trial.write().take().is_some());
    }

    pub fn new(cfg: &Config, period: Tick, closed: Tick) -> Result<Arc<Self>> {
        ensure!(
            cfg.stocks.len() == 5
                && period > closed
                && period.is_multiple_of(BAR)
                && closed.is_multiple_of(BAR)
                && closed >= cfg.schedule.max_tick_skew.saturating_sub(1),
            "daily strategies need five stocks and a session pause covering the tick skew"
        );
        Ok(Arc::new(Self {
            period,
            closed,
            #[cfg(feature = "dividend-branch-audit")]
            trial: Default::default(),
            days: (0..cfg.ticks.div_ceil(period))
                .map(|_| Default::default())
                .collect(),
        }))
    }

    pub fn attach(self: &Arc<Self>, shared: &mut Shared<'_>) -> Result<()> {
        let Some(world) = shared.dividends.as_mut() else {
            anyhow::bail!("private market required");
        };
        ensure!(
            world.five.is_some()
                && world.daily.is_none()
                && shared.cfg.ticks.div_ceil(self.period) as usize == self.days.len()
                && self.closed >= shared.cfg.schedule.max_tick_skew.saturating_sub(1),
            "invalid daily tape"
        );
        world.daily = Some(Arc::clone(self));
        Ok(())
    }

    pub(crate) fn advance(&self, stock: usize, m: &StockMarket, tick: Tick) {
        let day = m.mark_tick() / self.period;
        if tick / self.period <= day {
            return;
        }
        let slot = &self.days[day as usize][stock];
        let start = day * self.period;
        let end = start + self.period - self.closed;
        let mut range = Range::default();
        // Archived candles are in five-tick order, then the still-live
        // suffix is in match order. The two parts can share a candle.
        if let Some(archive) = &m.dividend_archive {
            for b in &archive.bars[(start / BAR) as usize..(end / BAR) as usize] {
                if let (Some(h), Some(l), Some(c)) = (b.high, b.low, b.close) {
                    range.record(b.end / BAR, h, l, c);
                }
            }
        }
        // The shared pause separates adjacent sessions even with lagged orders.
        let i = m.tape.partition_point(|f| f.tick < start);
        for f in &m.tape[i..] {
            if f.tick < end {
                range.record(f.tick / BAR, f.price, f.price, f.price);
            }
        }
        #[cfg(feature = "dividend-branch-audit")]
        if let Some(days) = self.trial.write().as_mut() {
            assert!(slot.get().is_none());
            assert!(days.insert((day, stock), range.bar).is_none());
            return;
        }
        slot.set(range.bar).expect("a session is published once");
    }

    /// Only the audit runner compares the live feed with the independent
    /// end-of-run tape. The last session never had another opening.
    pub(super) fn audit(&self, stock: usize, bars: &[Bar]) -> Result<()> {
        let width = (self.period / BAR) as usize;
        for (d, row) in self
            .days
            .iter()
            .enumerate()
            .take(self.days.len().saturating_sub(1))
        {
            let day = &bars[d * width..(d + 1) * width - (self.closed / BAR) as usize];
            let expected = day
                .iter()
                .rev()
                .find_map(|b| b.close)
                .map(|close| DividendBar {
                    high: day.iter().filter_map(|b| b.high).max().unwrap(),
                    low: day.iter().filter_map(|b| b.low).min().unwrap(),
                    close,
                });
            ensure!(
                row[stock].get() == Some(&expected),
                "daily feed differs from prints, stock {stock} day {d}"
            );
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::book::TapeEntry;
    use crate::dividend_lab::TradeArchive;
    use bot_api::Side;

    #[cfg(feature = "dividend-branch-audit")]
    #[test]
    fn branch_closing_bars_do_not_reach_the_next_run() {
        let tape = DailyTape {
            period: 20,
            closed: 5,
            days: vec![Default::default(); 3],
            trial: Default::default(),
        };
        for price in [120, 150, 100] {
            if price != 100 {
                assert_eq!(tape.start_trial(), 15);
            }
            let mut m = StockMarket::new(999, 20);
            m.tape.push(TapeEntry {
                tick: 14,
                price,
                qty: 1,
                aggressor: Side::Buy,
                taker: 0,
                maker: 1,
            });
            m.advance_to(19);
            assert!(tape.bar(0, 0).is_none());
            tape.advance(0, &m, 20);
            assert_eq!(tape.bar(0, 0).unwrap().close, price);
            if price != 100 {
                tape.end_trial();
                assert!(tape.bar(0, 0).is_none());
            }
        }
        assert_eq!(tape.bar(0, 0).unwrap().close, 100);
    }
    #[test]
    fn prior_day_uses_real_extremes_and_last_bucket_with_or_without_compaction() {
        for compact in [false, true] {
            let tape = DailyTape {
                period: 20,
                closed: 5,
                days: vec![Default::default(); 3],
                #[cfg(feature = "dividend-branch-audit")]
                trial: Default::default(),
            };
            let mut m = StockMarket::new(999, 20);
            let mut bars = TradeArchive::new(60);
            let put = |m: &mut StockMarket, tick, price| {
                m.tape.push(TapeEntry {
                    tick,
                    price,
                    qty: 1,
                    aggressor: Side::Sell,
                    taker: 0,
                    maker: 1,
                })
            };
            if compact {
                let mut old = TradeArchive::new(60);
                old.bars[0].high = Some(125);
                old.bars[0].low = Some(95);
                old.bars[0].close = Some(95);
                m.dividend_archive = Some(Box::new(old));
            } else {
                put(&mut m, 1, 125);
                put(&mut m, 3, 95);
            }
            put(&mut m, 10, 100);
            put(&mut m, 12, 109);
            put(&mut m, 9, 80);
            tape.advance(0, &m, 19);
            assert!(tape.bar(0, 0).is_none());
            m.advance_to(19);
            tape.advance(0, &m, 20);
            assert_eq!(
                tape.bar(0, 0),
                Some(DividendBar {
                    high: 125,
                    low: 80,
                    close: 109
                })
            );
            assert!(tape.bar(0, 1).is_none());
            m.advance_to(20);
            tape.advance(0, &m, 40);
            assert!(tape.bar(0, 1).is_none());
            bars.bars[0].high = Some(125);
            bars.bars[1].low = Some(80);
            bars.bars[2].close = Some(109);
            tape.audit(0, &bars.bars).unwrap();
            bars.bars[2].close = Some(80);
            assert!(tape.audit(0, &bars.bars).is_err());
        }
    }
}

#[derive(Default)]
struct Range {
    last: Tick,
    bar: Option<DividendBar>,
}

impl Range {
    fn record(&mut self, bucket: Tick, high: Price, low: Price, close: Price) {
        let b = self.bar.get_or_insert(DividendBar { high, low, close });
        b.high = b.high.max(high);
        b.low = b.low.min(low);
        // Match the published candles if a late taker prints in a prior bucket.
        if bucket >= self.last {
            self.last = bucket;
            b.close = close;
        }
    }
}
