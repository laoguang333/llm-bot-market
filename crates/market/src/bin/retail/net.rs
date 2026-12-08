use super::{Bar, Variant, N};
use anyhow::{ensure, Result};
use serde::Deserialize;
use std::{fs, path::Path};

#[derive(Deserialize)]
pub(super) struct Layer {
    mean: Vec<f32>,
    std: Vec<f32>,
    w: Vec<f32>,
    bias: Vec<f32>,
    out: Vec<f32>,
    offset: Vec<f32>,
    pub(super) input: Vec<f32>,
    check: Vec<f32>,
}

impl Layer {
    pub(super) fn forward(&self, x: &[f32]) -> [f32; 4] {
        let mut z = [0.; 48];
        for i in 0..x.len() {
            z[i] = ((x[i] - self.mean[i]) / self.std[i]).clamp(-5., 5.);
        }
        let mut y = [0.; 4];
        y[..self.offset.len()].copy_from_slice(&self.offset);
        let h = self.bias.len();
        for (k, weights) in self.w.chunks_exact(x.len()).enumerate() {
            let hidden = weights
                .iter()
                .zip(z.iter())
                .fold(self.bias[k], |v, (a, b)| v + a * b)
                .tanh();
            for j in 0..self.offset.len() {
                y[j] += hidden * self.out[j * h + k];
            }
        }
        y
    }
    pub(super) fn verify(&self, n: usize, h: usize, k: usize) -> Result<()> {
        ensure!(
            self.w.len() == h * n
                && self.mean.len() == n
                && self.std.len() == n
                && self.bias.len() == h
                && self.out.len() == k * h
                && self.offset.len() == k
                && self.input.len() == n
                && self.check.len() == k,
            "network shape"
        );
        let y = self.forward(&self.input);
        ensure!(
            self.check
                .iter()
                .zip(y)
                .all(|(a, b)| (a - b).abs() < 0.0001),
            "PyTorch forward mismatch"
        );
        Ok(())
    }
}

#[derive(Deserialize)]
pub struct Brain {
    code: String,
    pub unit: f32,
    tick: Layer,
    bars: Layer,
    boll: Layer,
    full: Layer,
    horizon: Vec<usize>,
    #[serde(skip)]
    private: Vec<f32>,
    #[serde(skip)]
    loss_private: Vec<f32>,
}

impl Brain {
    pub fn load(root: &Path, c: &str) -> Result<Self> {
        let mut m: Self = serde_json::from_slice(&fs::read(root.join(format!("{c}.json")))?)?;
        let w = fs::read(root.join(format!("{c}.bin")))?;
        ensure!(
            w.len() == N * 30 * 4
                && m.code == c
                && m.unit > 0.
                && m.horizon.len() == N
                && m.horizon.iter().all(|x| *x < 3),
            "model metadata"
        );
        m.private = w
            .as_chunks::<4>()
            .0
            .iter()
            .copied()
            .map(f32::from_le_bytes)
            .collect();
        let alt = fs::read(root.join(format!("{c}.loss.bin")))?;
        ensure!(alt.len() == w.len(), "inventory alternative");
        m.loss_private = alt
            .as_chunks::<4>()
            .0
            .iter()
            .copied()
            .map(f32::from_le_bytes)
            .collect();
        m.tick.verify(3, 12, 3)?;
        m.bars.verify(18, 32, 4)?;
        m.boll.verify(30, 32, 4)?;
        m.full.verify(45, 32, 4)?;
        Ok(m)
    }
    pub fn forecast(&self, kind: Variant, bars: &[Bar]) -> [f32; 4] {
        self.scaled(kind, bars, 1)
    }
    pub fn scaled(&self, kind: Variant, bars: &[Bar], scale: usize) -> [f32; 4] {
        let (n, layer) = match kind {
            Variant::Tick => return [0., 0., 0., 0.75],
            Variant::Bars => (6, &self.bars),
            Variant::Boll => (10, &self.boll),
            Variant::Full => (15, &self.full),
        };
        let x = scaled_features(bars, self.unit, scale);
        self.predict(x, n, layer)
    }
    fn predict(&self, x: [[f32; 15]; 3], n: usize, layer: &Layer) -> [f32; 4] {
        let mut input = [0.; 45];
        for i in 0..3 {
            input[i * n..(i + 1) * n].copy_from_slice(&x[i][..n]);
        }
        let mut result = layer.forward(&input[..n * 3]);
        for row in input[..n * 3].chunks_exact_mut(n) {
            row.swap(1, 2);
            if n == 15 {
                row.swap(13, 14);
            }
            for j in [0, 3, 4, 6, 8, 11, 12, 13, 14] {
                if j < n {
                    row[j] = -row[j];
                }
            }
        }
        let mirror = layer.forward(&input[..n * 3]);
        for j in 0..4 {
            result[j] = (result[j] + if j == 3 { mirror[j] } else { -mirror[j] }) * 0.5;
        }
        result
    }
    pub fn policy(
        &self,
        i: usize,
        mut personal: [f32; 10],
        forecast: [f32; 4],
        micro: [f32; 3],
        loss_only: bool,
    ) -> ([f32; 3], f32) {
        personal[7] = forecast[self.horizon[i - 1]].clamp(-1., 1.);
        personal[8] = personal[1] * forecast[3].clamp(0.1, 2.);
        let weights = if loss_only {
            &self.loss_private
        } else {
            &self.private
        };
        let w = &weights[(i - 1) * 30..i * 30];
        let mut logits = [0.; 3];
        for (v, p) in personal.iter().zip(w.as_chunks::<3>().0) {
            for j in 0..3 {
                logits[j] += v * p[j];
            }
        }
        let mut t = self.tick.forward(&micro);
        let mirror = self.tick.forward(&[-micro[0], micro[1], -micro[2]]);
        for j in 0..3 {
            t[j] = (t[j] + mirror[2 - j]) * 0.5;
        }
        // Merge the two log-probability estimates with a tempered tick term.
        for j in 0..3 {
            logits[j] += 0.25 * t[j];
        }
        let peak = logits[0].max(logits[1]).max(logits[2]);
        let mut p = logits.map(|v| (v - peak).exp());
        let z = p.iter().sum::<f32>();
        for v in &mut p {
            *v /= z;
        }
        let active = (t[0] - t[1]).exp() + (t[2] - t[1]).exp();
        (p, active / (1. + active))
    }
}

// Trailing 1, 5 and 30 trading-minute bars, aligned to the last complete
// minute. Missing prehistory at launch is flat; the first 640 minutes burn in.
pub fn features(bars: &[Bar], unit: f32) -> [[f32; 15]; 3] {
    scaled_features(bars, unit, 1)
}
fn scaled_features(bars: &[Bar], unit: f32, scale: usize) -> [[f32; 15]; 3] {
    shared_features::<true>(bars, unit, scale)
}

pub(super) fn shared_features<const LEGACY: bool>(
    bars: &[Bar],
    unit: f32,
    scale: usize,
) -> [[f32; 15]; 3] {
    let mut out = [[0.; 15]; 3];
    for (q, k) in [1, 5, 30].into_iter().enumerate() {
        let k = k * scale;
        let mut c = [0.; 21];
        let (mut hi, mut lo, mut vol) = ([0.; 20], [0.; 20], [0.; 20]);
        let mut open = 0.;
        for j in 0..21 {
            let end = bars.len().saturating_sub(j * k);
            c[j] = bars[end.saturating_sub(1)].c as f32;
            if j == 20 {
                break;
            }
            hi[j] = c[j];
            lo[j] = c[j];
            for b in &bars[end.saturating_sub(k)..end] {
                hi[j] = hi[j].max(b.h as f32);
                lo[j] = lo[j].min(b.l as f32);
                vol[j] += b.v as f32;
            }
            if j == 0 {
                open = bars[end.saturating_sub(k)].o as f32;
            }
        }
        let d = unit * (k as f32).sqrt();
        let mean = |a: &[f32]| a.iter().sum::<f32>() / a.len() as f32;
        let dev = |a: &[f32], m: f32| {
            (a.iter().map(|v| (v - m).powi(2)).sum::<f32>() / a.len() as f32).sqrt()
        };
        let ma = mean(&c[..20]);
        let prev = mean(&c[1..]);
        let sd = dev(&c[..20], ma);
        let old = dev(&c[1..], prev);
        let (range, momentum) = if LEGACY {
            let atr = (0..14)
                .map(|i| hi[i].max(c[i + 1]) - lo[i].min(c[i + 1]))
                .sum::<f32>()
                / 14.;
            let abs = (0..14).map(|i| (c[i] - c[i + 1]).abs()).sum::<f32>();
            (atr / d, (c[0] - c[14]) / (abs + 0.01 * d))
        } else {
            (0., 0.)
        };
        let top = hi[1..].iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let bottom = lo[1..].iter().copied().fold(f32::INFINITY, f32::min);
        out[q] = [
            (c[0] - open) / d,
            (hi[0] - c[0]) / d,
            (c[0] - lo[0]) / d,
            (c[1] - c[2]) / d,
            (c[2] - c[3]) / d,
            ((vol[0] + 1.) / (mean(&vol) + 1.)).ln(),
            (c[0] - ma) / (2. * sd + 0.1 * d),
            4. * sd / d,
            (ma - prev) / d,
            4. * (sd - old) / d,
            range,
            momentum,
            (mean(&c[..5]) - ma) / d,
            (c[0] - top) / d,
            (c[0] - bottom) / d,
        ]
        .map(|v| v.clamp(-10., 10.));
    }
    out
}
