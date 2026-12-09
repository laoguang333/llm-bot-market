//! Placement after a two-line bot has chosen a side and size.
use super::*;

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Style {
    Baseline,
    Levels,
    MarketMix,
    Redraw,
    Cross,
    Personal,
    LiquidityDraw,
    LiquidityGroups,
    LiquidityCommon,
    Chart,
    ChartLevels,
    ChartMarket,
    ChartProtected,
}

// Symmetric liquidity controls. No side or forecast is passed to this lottery.
// Refresh each state with probability 1/4 per minute, stationary high-state odds 1/4.
pub(super) fn refresh(states: &mut [bool; 8], seed: u64, minute: usize) {
    let mut noise =
        ChaCha8Rng::seed_from_u64(seed ^ 0x764ad53058dfc301 ^ (minute as u64).rotate_left(27));
    for state in states {
        let bits = noise.gen::<u32>();
        if minute == 0 || bits & 3 == 0 {
            *state = (bits >> 2) & 3 == 0;
        }
    }
}
pub(super) fn liquidity_terms(
    style: Style,
    fast: bool,
    pct: u32,
    unit: f32,
    draw: f32,
    market_draw: f32,
) -> (f32, i64) {
    let base = pct as f32;
    let delta = (0.4 * base).min((100. - base) / 3.);
    let (rate, width) = if fast {
        (base + 3. * delta, 3.)
    } else {
        (base - delta, 0.7)
    };
    match style {
        Style::ChartLevels => (base, (draw * unit * width) as i64),
        Style::ChartMarket => (rate, (draw * unit * 0.7) as i64),
        Style::ChartProtected if fast && market_draw >= base - delta && market_draw < rate => {
            (0., -(draw * unit).round() as i64)
        }
        _ => (rate, (draw * unit * width) as i64),
    }
}

// One of each type in every four accounts. Rotate assignments between blocks
// so that execution style is not just the personal network's index modulo four.
fn resident(account: usize) -> usize {
    let n = account - 1;
    let rotation = ((n / 4) as u32).wrapping_mul(0x9e37_79b9) >> 30;
    (n + rotation as usize) % 4
}

impl Style {
    pub(super) fn reads_shape(self) -> bool {
        matches!(
            self,
            Self::Chart | Self::ChartLevels | Self::ChartMarket | Self::ChartProtected
        )
    }
    pub(super) fn liquidity(
        self,
        account: usize,
        lottery: u32,
        states: &[bool; 8],
        chart: f32,
    ) -> Option<bool> {
        match self {
            Self::LiquidityDraw => Some((lottery >> 1) & 3 == 0),
            Self::LiquidityGroups => Some(states[phase(account, 8)]),
            Self::LiquidityCommon => Some(states[0]),
            s if s.reads_shape() => Some(((lottery >> 8) as f32 / 16777216.) < chart),
            _ => None,
        }
    }
    pub(super) fn terms(
        self,
        account: usize,
        lottery: u32,
        pct: u32,
        unit: f32,
        conviction: f32,
        draw: f32,
    ) -> (f32, i64) {
        let group = match self {
            Self::Personal | Self::MarketMix => resident(account),
            _ => ((lottery >> 1) & 3) as usize, // bit zero already selects active accounts
        };
        let base = pct as f32;
        let market_pct = match self {
            Self::MarketMix | Self::Redraw | Self::Cross | Self::Personal => {
                base + [-0.8, -0.4, 0.2, 1.][group] * base.min(100. - base)
            }
            _ => base,
        };
        let distance = match self {
            Self::Baseline | Self::MarketMix => draw * unit * (1. - 0.5 * conviction),
            _ => {
                let near_band = if self == Self::Cross {
                    (-1.5, 0.5)
                } else {
                    (0., 0.5)
                };
                let (near, far) = [(1.5, 5.5), (0.5, 2.5), (0., 1.25), near_band][group];
                unit * (near + (far - near) * draw)
            }
        };
        (market_pct, distance as i64)
    }
}

pub(super) fn phase(account: usize, count: usize) -> usize {
    if count == 1 {
        return 0;
    }
    let n = account - 1;
    let rotation = ((n / count) as u32).wrapping_mul(0x85eb_ca6b) >> 16;
    (n + rotation as usize) % count
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn common_and_independent_liquidity_have_the_same_order_terms() {
        let mut states = [false; 8];
        refresh(&mut states, 42, 0);
        let mut branch = states;
        for t in 1..60 {
            refresh(&mut states, 42, t);
            refresh(&mut branch, 42, t);
            assert_eq!(states, branch);
            for id in 1..=10 {
                assert_eq!(
                    Style::LiquidityCommon.liquidity(id, id as u32, &states, 0.1),
                    Some(states[0])
                );
            }
        }
        for s in [
            Style::LiquidityCommon,
            Style::LiquidityGroups,
            Style::LiquidityDraw,
            Style::Chart,
        ] {
            assert_eq!(liquidity_terms(s, false, 25, 4., 0.5, 30.), (15., 1));
            assert_eq!(liquidity_terms(s, true, 25, 4., 0.5, 30.), (55., 6));
        }
        let protected = Style::ChartProtected;
        assert_eq!(
            liquidity_terms(protected, true, 25, 4., 0.75, 30.),
            (0., -3)
        );
        assert_eq!(
            liquidity_terms(protected, true, 25, 4., 0.75, 10.),
            (55., 9)
        );
        assert_eq!(
            liquidity_terms(protected, true, 25, 4., 0.75, 60.),
            (55., 9)
        );
        assert_eq!(
            liquidity_terms(protected, false, 25, 4., 0.75, 30.),
            (15., 2)
        );
    }
    #[test]
    fn matched_propensities_and_persistent_vs_independent_lots() {
        for first in [1, 401, 9001] {
            let mut counts = [0; 4];
            for i in first..first + 400 {
                counts[resident(i)] += 1;
            }
            assert_eq!(counts, [100; 4]);
        }
        for pct in [0, 25, 45, 70, 100] {
            let mut rates = [0.; 4];
            for (g, r) in rates.iter_mut().enumerate() {
                let (p, d) = Style::Redraw.terms(1, 2 * g as u32, pct, 4., 0.5, 0.75);
                assert!((0. ..=100.).contains(&p) && d >= 0);
                *r = p;
                let id = (1..=4).find(|i| resident(*i) == g).unwrap();
                for lottery in [0, 6] {
                    assert_eq!(
                        Style::Personal.terms(id, lottery, pct, 4., 0.5, 0.75),
                        (p, d)
                    );
                }
            }
            assert!((rates.iter().sum::<f32>() / 4. - pct as f32).abs() < 1e-5);
        }
    }
}
