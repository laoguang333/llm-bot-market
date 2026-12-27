//! Build sessions only after the market has settled. All boundaries align
//! to the existing 5-tick candles. Never carry a price through an empty day.
use super::Reports;
use super::{Bar, BAR};
use anyhow::{ensure, Result};
use bot_api::{Money, Tick};
use serde::Serialize;
use serde_json::{json, Value};

#[derive(Default, Serialize)]
struct Day {
    start: Tick,
    end: Tick, // exclusive end of the available part
    first_bar_end: Option<Tick>,
    last_bar_end: Option<Tick>,
    previous_close: Option<Money>,
    open: Option<Money>,
    high: Option<Money>,
    low: Option<Money>,
    close: Option<Money>,
    close_30: Option<Money>,
    volume: i64,
    pause_trades: usize,
    gap_bps: Option<f64>,
    // Signed distance from the previous day's high/low, in cents.
    open_outside: Option<Money>,
    // Signed separation of the two full traded ranges, in cents.
    range_gap: Option<Money>,
}

fn separation(lo: Money, hi: Money, prev_low: Money, prev_high: Money) -> Money {
    (lo - prev_high).max(0) + (hi - prev_low).min(0)
}

fn sessions(bars: &[Bar], ticks: Tick, period: Tick, closed: Tick) -> Vec<Day> {
    let mut rows: Vec<Day> = Vec::new();
    for (i, chunk) in bars.chunks((period / BAR) as usize).enumerate() {
        let start = i as Tick * period;
        let end = (start + period - closed).min(ticks);
        let mut day = Day {
            start,
            end,
            ..Default::default()
        };
        for b in chunk {
            if b.end >= end {
                day.pause_trades += b.trades;
                continue;
            }
            if let (Some(open), Some(close), Some(low), Some(high)) =
                (b.open, b.close, b.low, b.high)
            {
                day.open.get_or_insert(open);
                day.first_bar_end.get_or_insert(b.end);
                day.last_bar_end = Some(b.end);
                day.close = Some(close);
                day.high = Some(day.high.unwrap_or(high).max(high));
                day.low = Some(day.low.unwrap_or(low).min(low));
                if b.end < start + 30 {
                    day.close_30 = Some(close);
                }
                day.volume += b.volume;
            }
        }
        if let Some(last) = rows.last().filter(|d| d.pause_trades == 0) {
            if let (Some(open), Some(close)) = (day.open, last.close) {
                day.previous_close = Some(close);
                day.gap_bps = Some((open - close) as f64 * 10_000.0 / close as f64);
                let (lo, hi) = (last.low.unwrap(), last.high.unwrap());
                day.open_outside = Some(separation(open, open, lo, hi));
                // A partial final day cannot establish a full-day gap.
                if end == start + period - closed {
                    day.range_gap = Some(separation(day.low.unwrap(), day.high.unwrap(), lo, hi));
                }
            }
        }
        rows.push(day);
    }
    rows
}

pub(super) fn save(
    dir: Option<Reports<'_>>,
    bars: &[Vec<Bar>],
    names: &[&String],
    ticks: Tick,
    period: Tick,
    closed: Tick,
) -> Result<Value> {
    ensure!(
        period > 0 && closed < period && period.is_multiple_of(BAR) && closed.is_multiple_of(BAR),
        "misaligned session"
    );
    let data: Vec<_> = bars
        .iter()
        .map(|v| sessions(v, ticks, period, closed))
        .collect();
    let mut counts = Vec::new();
    for (name, days) in names.iter().zip(&data) {
        let gaps: Vec<_> = days.iter().filter_map(|d| d.gap_bps).collect();
        counts.push(json!({
            "stock":name,
            "observed":gaps.len(),
            "at_least_1pct":gaps.iter().filter(|d|d.abs()>=100.).count(),
            "up_bps":gaps.iter().copied().filter(|g| *g>0.).reduce(f64::max),
            "down_bps":gaps.iter().copied().filter(|g| *g<0.).reduce(f64::min),
            "opened_outside":days.iter().filter(|d|d.open_outside.is_some_and(|x|x!=0)).count(),
            "separate_ranges":days.iter().filter(|d|d.range_gap.is_some_and(|x|x!=0)).count(),
            "pause_trades":days.iter().map(|d|d.pause_trades).sum::<usize>()
        }));
    }
    if let Some(dir) = dir {
        dir.json(
            "sessions.json",
            &json!({"stocks":names,"bars":data,"period":period,"closed":closed}),
        )?;
    }
    Ok(json!(counts))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn candle(end: Tick, open: Money, close: Money) -> Bar {
        Bar {
            end,
            open: Some(open),
            close: Some(close),
            high: Some(open.max(close)),
            low: Some(open.min(close)),
            volume: 3,
            trades: 2,
            ..Default::default()
        }
    }
    #[test]
    fn compare_first_and_last_real_prints_not_marks_or_prior_stale_days() {
        let blank = |end| Bar {
            end,
            ..Default::default()
        };
        let input = [
            candle(4, 100, 110),
            blank(9),
            blank(14),
            blank(19),
            blank(24),
            candle(29, 120, 108),
            blank(34),
            blank(39),
            candle(44, 99, 96),
            blank(49),
            blank(54),
            blank(59),
            blank(64),
            blank(69),
            blank(74),
            blank(79),
            candle(84, 80, 81),
        ];
        let d = sessions(&input, 85, 20, 5);
        assert_eq!(d[1].previous_close, Some(110));
        assert_eq!(d[1].open_outside, Some(10));
        assert_eq!(d[1].range_gap, Some(0));
        assert_eq!(d[2].range_gap, Some(-9));
        assert!(d[3].gap_bps.is_none() && d[4].gap_bps.is_none());
        assert_eq!(d[4].close, Some(81));
    }
    #[test]
    fn interrupted_pause_is_not_a_gap_and_partial_sessions_cannot_confirm_separation() {
        let data = [
            candle(4, 100, 101),
            candle(9, 90, 90),
            candle(14, 111, 110),
            Bar {
                end: 19,
                ..Default::default()
            },
            candle(22, 100, 99),
        ];
        let d = sessions(&data, 23, 10, 5);
        assert_eq!(d[0].pause_trades, 2);
        assert!(d[1].gap_bps.is_none());
        assert_eq!(d[2].range_gap, None);
    }
}
