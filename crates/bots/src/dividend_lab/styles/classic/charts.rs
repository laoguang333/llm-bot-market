//! Only public calculations are shared. A trader with personal tick t asks
//! for exactly t / period completed sessions, including after a handover.
use bot_api::{DividendBar, DividendHistory, Price, Tick};
use std::sync::{Arc, Mutex};

pub struct Charts {
    pub(in crate::dividend_lab::styles) period: Tick,
    tape: Arc<dyn DividendHistory>,
    sheets: Mutex<Vec<Arc<Sheet>>>,
}

#[derive(Default)]
pub(super) struct Sheet {
    pub stocks: [Study; 5],
    pub pairs: Vec<Pair>,
}

#[derive(Default, Clone, Copy, Debug)]
pub(super) struct Study {
    pub n: f64,
    pub high20: Price,
    pub high55: Option<Price>,
    pub low10: Price,
    pub low20: Price,
    pub close: Price,
    pub mean: f64,
    pub lower: [f64; 2],
    pub reentry: [bool; 2],
    pub fast: [f64; 2],
    pub spreads: [Option<f64>; 2],
    pub cross_age: [Option<Tick>; 2],
    pub reset_day: [Option<Tick>; 2],
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Pair {
    pub a: usize,
    pub b: usize,
    pub corr: f64,
    pub center: f64,
    pub sigma: f64,
}

impl Charts {
    pub fn new(tape: Arc<dyn DividendHistory>) -> Arc<Self> {
        Arc::new(Self {
            period: tape.period(),
            tape,
            sheets: Mutex::new(vec![Arc::default()]),
        })
    }

    #[cfg(feature = "dividend-branch-audit")]
    pub fn checkpoint(&self) -> impl Fn() + '_ {
        let len = self.sheets.lock().unwrap().len();
        move || self.sheets.lock().unwrap().truncate(len)
    }

    /// This lock is taken only on a desk's first active decision in a new
    /// session, never on a trade or during a resting tick. Old snapshots
    /// remain immutable for other workers still using an earlier day.
    pub(super) fn through(&self, completed: Tick) -> Arc<Sheet> {
        let mut sheets = self.sheets.lock().unwrap();
        while sheets.len() <= completed as usize {
            let count = sheets.len() as Tick;
            let bars: [Vec<DividendBar>; 5] = std::array::from_fn(|s| {
                (count.saturating_sub(55)..count)
                    .rev()
                    .map_while(|day| self.tape.bar(s, day))
                    .collect()
            });
            let sheet = Sheet::from_bars(&bars, sheets.last().unwrap(), count - 1);
            sheets.push(Arc::new(sheet));
        }
        Arc::clone(&sheets[completed as usize])
    }
}

impl Sheet {
    fn from_bars(bars: &[Vec<DividendBar>; 5], prior: &Self, day: Tick) -> Self {
        let stocks = std::array::from_fn(|i| Study::new(&bars[i], prior.stocks[i], day));
        let mut pairs = Vec::new();
        for a in 0..5 {
            for b in a + 1..5 {
                if let Some(pair) = Pair::estimate(a, b, &bars[a], &bars[b]) {
                    pairs.push(pair);
                }
            }
        }
        pairs.sort_by(|a, b| b.corr.total_cmp(&a.corr));
        Self { stocks, pairs }
    }
}

fn true_range(b: DividendBar, previous: Price) -> f64 {
    (b.high.max(previous) - b.low.min(previous)) as f64
}

impl Study {
    // Bars are newest first. An empty day breaks the chain instead of
    // inventing a flat close or treating an old print as yesterday's.
    fn new(bars: &[DividendBar], prev: Self, day: Tick) -> Self {
        if bars.len() < 20 {
            return Self {
                reset_day: prev.reset_day,
                ..Default::default()
            };
        }
        let close = bars[0].close;
        let n = if bars.len() == 20 {
            let first = bars[19];
            (bars
                .windows(2)
                .map(|p| true_range(p[0], p[1].close))
                .sum::<f64>()
                + (first.high - first.low) as f64)
                / 20.
        } else {
            (19. * prev.n + true_range(bars[0], bars[1].close)) / 20.
        };
        let high = |len| bars[..len].iter().map(|b| b.high).max().unwrap();
        let low = |len| bars[..len].iter().map(|b| b.low).min().unwrap();
        let sma = |len: usize| bars[..len].iter().map(|b| b.close as f64).sum::<f64>() / len as f64;
        let mean = sma(20);
        let variance = bars[..20]
            .iter()
            .map(|b| (b.close as f64 - mean).powi(2))
            .sum::<f64>()
            / 20.;
        let lower = [1.8, 2.0].map(|k| mean - k * variance.sqrt());
        let fast = [sma(5), sma(10)];
        let spreads = [
            Some(fast[0] - mean),
            (bars.len() >= 40).then(|| fast[1] - sma(40)),
        ];
        // A short pullback window is valid only while the cross is intact.
        let cross_age = std::array::from_fn(|i| match (prev.spreads[i], spreads[i]) {
            (Some(p), Some(x)) if p <= 0. && x > 0. => Some(0),
            (_, Some(x)) if x > 0. => prev.cross_age[i].filter(|&age| age < 2).map(|age| age + 1),
            _ => None,
        });
        Self {
            n,
            close,
            mean,
            lower,
            spreads,
            fast,
            cross_age,
            // Match each Turtle's existing exit horizon. A missed session
            // still has a public close; a day with no prints cannot reset it.
            reset_day: std::array::from_fn(|i| {
                if close as f64 <= [fast[1], mean][i] {
                    Some(day)
                } else {
                    prev.reset_day[i]
                }
            }),
            high20: high(20),
            high55: (bars.len() >= 55).then(|| high(55)),
            low10: low(10),
            low20: low(20),
            reentry: std::array::from_fn(|i| {
                (prev.close as f64) < prev.lower[i]
                    && close > prev.close
                    && close as f64 >= lower[i]
                    && (close as f64) < mean
            }),
        }
    }
}

impl Pair {
    /// Look for recent co-movement in returns, not correlation between
    /// drifting price levels. The dispersion is that of log price ratios.
    fn estimate(a: usize, b: usize, x: &[DividendBar], y: &[DividendBar]) -> Option<Self> {
        if x.len().min(y.len()) < 21 {
            return None;
        }
        let (mut sx, mut sy, mut xx, mut yy, mut xy, mut sum, mut sq) =
            (0., 0., 0., 0., 0., 0., 0.);
        for i in 0..20 {
            let rx = (x[i].close as f64 / x[i + 1].close as f64).ln();
            let ry = (y[i].close as f64 / y[i + 1].close as f64).ln();
            let ratio = (x[i].close as f64 / y[i].close as f64).ln();
            sx += rx;
            sy += ry;
            xx += rx * rx;
            yy += ry * ry;
            xy += rx * ry;
            sum += ratio;
            sq += ratio * ratio;
        }
        let den = ((xx - sx * sx / 20.).max(0.) * (yy - sy * sy / 20.).max(0.)).sqrt();
        let center = sum / 20.;
        let sigma = (sq / 20. - center * center).max(0.).sqrt();
        if den < 1e-12 || sigma < 1e-6 {
            return None;
        }
        let corr = (xy - sx * sy / 20.) / den;
        (corr >= 0.30).then_some(Self {
            a,
            b,
            corr,
            center,
            sigma,
        })
    }
}
