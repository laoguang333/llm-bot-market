//! Only point-in-time predictions can influence the next native plan.
//! Longer realized targets exist solely in the Python trainer.
use super::*;

type Trend = [f32; 12];
impl Policy {
    pub(super) fn forecast(self) -> bool {
        matches!(
            self,
            Self::Pressure | Self::Indicator | Self::Joint | Self::Cascade
        )
    }
}

#[derive(Deserialize)]
struct Branch {
    input: Layer,
    output: Layer,
    signal: Option<Layer>,
    // Auxiliary-only weights, exported so the offline scores can be replicated.
    flow: Option<Layer>,
}
#[derive(Deserialize)]
struct Example {
    x: Vec<f32>,
    logits: [Scores; 4],
    signal: [Trend; 2],
}
#[derive(Deserialize)]
pub(super) struct Forecast {
    seconds: usize,
    heads: [Branch; 3],
    bridge: Network,
    checks: [Example; 2],
}
#[derive(Deserialize)]
pub(super) struct Bundle {
    version: usize,
    code: String,
    pub(super) clocks: [Forecast; 4],
}

impl Forecast {
    pub(super) fn predict(
        &self,
        inputs: &[Input; 2],
        prior: Scores,
        policy: Policy,
    ) -> (Scores, Option<Trend>) {
        let net = &self.heads[match policy {
            Policy::Pressure => 0,
            Policy::Indicator => 1,
            Policy::Joint | Policy::Cascade => 2,
            _ => unreachable!(),
        }];
        let hidden = inputs
            .each_ref()
            .map(|x| net.input.apply::<D, 16>(x).map(f32::tanh));
        let [a, b] = hidden.each_ref().map(|x| net.output.apply::<16, K>(x));
        let mut logits: Scores = std::array::from_fn(|i| prior[i] + (a[i] + b[reverse(i)]) * 0.5);
        let trend = net.signal.as_ref().map(|layer| {
            let [u, v] = hidden.each_ref().map(|h| layer.apply::<16, 12>(h));
            // Three horizons. Each gives P(DIF up), P(DEA up) and the probabilities
            // of both lines independently exceeding their constant-price forecasts.
            let centered: Trend = std::array::from_fn(|i| ((u[i] - v[i]) * 0.25).tanh());
            if policy == Policy::Cascade {
                let left: Scores = self.bridge.apply(&centered);
                let right: Scores = self.bridge.apply(&centered.map(|v| -v));
                for i in 0..K {
                    logits[i] += (left[i] + right[reverse(i)]) * 0.5;
                }
            }
            centered.map(|p| (1. + p) * 0.5)
        });
        (logits, trend)
    }

    fn validate(&self, base: &Head) -> Result<()> {
        ensure!(
            base.seconds == self.seconds && self.bridge.valid(12, K),
            "wrong outlook clock"
        );
        for (i, n) in self.heads.iter().enumerate() {
            ensure!(
                n.input.valid(D, 16)
                    && n.output.valid(16, K)
                    && n.signal
                        .as_ref()
                        .map_or(i == 0, |l| i != 0 && l.valid(16, 12))
                    && n.flow
                        .as_ref()
                        .map_or(i == 1, |l| i != 1 && l.valid(16, 36)),
                "wrong outlook dimensions"
            );
        }
        for (c, original) in self.checks.iter().zip(&base.checks) {
            ensure!(
                c.x == original.x,
                "outlook and history feature snapshots differ"
            );
            let features = base.normalize(c.x.as_slice().try_into()?, 2);
            for (i, mode) in [
                Policy::Pressure,
                Policy::Indicator,
                Policy::Joint,
                Policy::Cascade,
            ]
            .into_iter()
            .enumerate()
            {
                let (scores, trend) = self.predict(&features, base.bias, mode);
                ensure!(
                    scores
                        .iter()
                        .zip(c.logits[i])
                        .all(|(x, y)| (x - y).abs() < 1e-4),
                    "outlook logits mismatch"
                );
                if let Some(p) = trend {
                    let expected = c.signal[usize::from(mode != Policy::Indicator)];
                    ensure!(
                        p.iter().zip(expected).all(|(x, y)| (x - y).abs() < 1e-5),
                        "indicator forecast mismatch"
                    );
                }
            }
        }
        Ok(())
    }
}

impl Bundle {
    pub(super) fn load(dir: &Path, base: &Learned) -> Result<Box<Self>> {
        let m: Box<Self> =
            serde_json::from_slice(&fs::read(dir.join(format!("{}.json", base.code)))?)?;
        ensure!(
            m.version == 1 && m.code == base.code,
            "wrong native outlook model"
        );
        for (a, b) in m.clocks.iter().zip(&base.heads) {
            a.validate(b)?;
        }
        Ok(m)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cascade_is_driven_by_predictions_from_the_same_closed_history() -> Result<()> {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../models");
        let mut model = Learned::load(&root.join("retail-memory"), "pp")?;
        assert!(!model.supports(Policy::Cascade));
        assert!(model.supports(Policy::Macd));
        model.prepare_policy(&root, Policy::Cascade)?;
        let bundle = model.outlook.as_ref().unwrap();
        for (head, clock) in model.heads.iter().zip(&bundle.clocks) {
            let x = head.normalize(clock.checks[0].x.as_slice().try_into()?, 2);
            let (plain, signal) = clock.predict(&x, head.bias, Policy::Joint);
            let (adjusted, estimate) = clock.predict(&x, head.bias, Policy::Cascade);
            assert_eq!(signal, estimate);
            assert_ne!(plain, adjusted);
            let (mirror, reverse_signal) = clock.predict(&[x[1], x[0]], head.bias, Policy::Cascade);
            for i in 0..K {
                assert!((mirror[i] - adjusted[reverse(i)]).abs() < 1e-5);
            }
            assert!(estimate
                .unwrap()
                .iter()
                .zip(reverse_signal.unwrap())
                .all(|(a, b)| (a + b - 1.).abs() < 1e-5));
            assert!(clock.predict(&x, head.bias, Policy::Pressure).1.is_none());
        }
        Ok(())
    }
}
